#pragma once

// Not retail: BF2142_GPU_PASS_STATS=<seconds> times the GPU's work per render
// pass of the world (the shadow maps, the enhanced mode's cascades, prepass,
// AO and TAA, the world pass) and logs each pass's mean, 95th percentile and
// max (ms) every <seconds> (5 if not a number), for finding what a mode
// costs on a given GPU. Unset, empty, 0 or negative, it's off: draw() records
// into the frame's one command buffer as always and each call is a branch.
//
// SDL's GPU API has no timestamp queries, so the passes are timed by fences:
// with the stats on, the frame first waits for the GPU to be idle (the last
// frame done), then each pass is recorded into a command buffer of its own,
// submitted and waited for; the time from the submit to the fence is the
// pass's. An empty command buffer timed the same way each frame is the
// submit's own cost ("overhead"), taken off every pass's time. What follows
// the last timed pass (the post-production, the HUD: the swapchain's) stays
// in the frame's own command buffer and isn't timed.
//
// A pass's mean is over every frame of the window, 0 for frames it didn't
// run in (the static atlas, say); "(n)" is how many frames it ran in.
//
// This serialises the CPU and the GPU, so the frame rate with it on is lower
// than without: read the passes' times from it, the frame rate from a run
// without it (BF2142_FRAME_STATS).

#include <SDL3/SDL_gpu.h>

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

namespace dice::hfe::render {

class GpuPassStats {
public:
	enum Pass {
		Shadows,  // renderShadows: the single region's maps (retail's)
		StaticCascades, // renderCascades: the static atlas (static meshes, terrain), in the frames it's drawn again
		Cascades, // renderCascades: the dynamic atlas (cleared and drawn every frame) and the Titans' tiles
		Depth,    // the enhanced prepass's depth (terrain, opaque meshes)
		GBuffer,  // its normals, linear depth and camera motion (gbuffer.frag)
		Motion,   // the moving meshes' and the first person's motion (TAA only)
		Ao,       // GTAO and its blur
		World,    // the world pass: sky, terrain, meshes, roads, water, decals, particles, shimmer, camouflage, first person
		Taa,      // the TAA resolve
		PassCount
	};

	explicit GpuPassStats(double intervalSeconds) : m_interval(static_cast<uint64_t>(intervalSeconds * 1e9)) {}

	static GpuPassStats& get()
	{
		static GpuPassStats stats(intervalFrom(std::getenv("BF2142_GPU_PASS_STATS")));
		return stats;
	}

	// As FrameStats::intervalFrom.
	static double intervalFrom(const char* value)
	{
		if (!value || !*value) {
			return 0.0;
		}
		char* end = nullptr;
		const double seconds = std::strtod(value, &end);
		if (end == value) {
			return 5.0;
		}
		return seconds > 0 ? seconds : 0.0;
	}

	static uint64_t now()
	{
		return static_cast<uint64_t>(
			std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch()).count());
	}

	bool enabled() const { return m_interval > 0; }
	bool active() const { return m_main != nullptr; }

	// The frame's timed part starts: the GPU drained, the submit's cost
	// measured, a command buffer of the stats' own for the first pass.
	// Returns `main` unchanged when off (or if a buffer can't be had).
	SDL_GPUCommandBuffer* begin(SDL_GPUDevice* device, SDL_GPUCommandBuffer* main)
	{
		if (!enabled() || active() || !device || !main) {
			return main;
		}
		SDL_WaitForGPUIdle(device);
		SDL_GPUCommandBuffer* empty = SDL_AcquireGPUCommandBuffer(device);
		if (!empty) {
			return main;
		}
		m_device = device;
		m_frame = {};
		m_ran = {};
		m_frame[PassCount] = timeSubmit(empty); // the overhead's slot
		SDL_GPUCommandBuffer* next = SDL_AcquireGPUCommandBuffer(device);
		if (!next) {
			m_device = nullptr;
			return main;
		}
		m_main = main;
		m_current = next;
		return next;
	}

	// The commands recorded since the last split are `pass`: submitted,
	// waited for and timed. Returns the buffer to record into next.
	SDL_GPUCommandBuffer* split(SDL_GPUCommandBuffer* commands, Pass pass)
	{
		if (!active() || commands == m_main) {
			return commands;
		}
		end(commands, pass);
		SDL_GPUCommandBuffer* next = SDL_AcquireGPUCommandBuffer(m_device);
		if (!next) {
			return stop();
		}
		m_current = next;
		return next;
	}

	// The last timed pass ends as `pass`; the rest goes into the frame's own buffer.
	SDL_GPUCommandBuffer* finish(SDL_GPUCommandBuffer* commands, Pass pass)
	{
		if (!active() || commands == m_main) {
			return commands;
		}
		end(commands, pass);
		return stop();
	}

	// The rest of the frame goes into its own buffer untimed (the world pass
	// draws into the swapchain, which only the frame's buffer may): what was
	// recorded since the last split is submitted untimed.
	SDL_GPUCommandBuffer* abandon(SDL_GPUCommandBuffer* commands)
	{
		if (!active() || commands == m_main) {
			return commands;
		}
		timeSubmit(commands);
		return stop();
	}

	// Counted per frame and reported beside the times (how often the
	// static cascade atlas was drawn again, ...).
	enum Count { StaticAtlasDrawn, CountCount };
	void count(Count what)
	{
		if (enabled()) {
			++m_counts[what];
		}
	}

	// After draw(): the frame's times are kept; past the interval, the
	// report (else ""). `width` x `height` is the frame's size.
	std::string endFrame(uint32_t width, uint32_t height)
	{
		if (!enabled()) {
			return {};
		}
		if (active()) {
			abandon(m_current); // a frame that never reached its finish (an early return)
		}
		if (m_frame[PassCount] == 0) {
			return {}; // not timed (begin never ran)
		}
		const uint64_t overhead = m_frame[PassCount];
		uint64_t total = 0;
		for (int p = 0; p < PassCount; ++p) {
			const uint64_t net = m_frame[p] > overhead * m_ran[p] ? m_frame[p] - overhead * m_ran[p] : 0;
			m_samples[p].push_back(net);
			if (m_ran[p]) {
				++m_framesRan[p];
			}
			total += net;
		}
		m_samples[PassCount].push_back(overhead);
		m_totals.push_back(total);
		m_frame = {};
		m_ran = {};
		m_width = width;
		m_height = height;
		const uint64_t nowNs = now();
		if (m_windowStart == 0) {
			m_windowStart = nowNs;
		}
		if (nowNs - m_windowStart < m_interval) {
			return {};
		}
		static const char* const kNames[PassCount + 1] = {"shadows", "static-cascades", "cascades", "depth", "gbuffer", "motion", "ao", "world",
			"taa", "overhead"};
		const size_t frames = m_totals.size();
		char line[200];
		std::snprintf(line, sizeof line, "gpu-pass-stats: %ux%u, %zu frames; ms mean/p95/max (frames run):", m_width, m_height,
			frames);
		std::string report = line;
		for (int p = 0; p <= PassCount; ++p) {
			std::vector<uint64_t>& v = m_samples[p];
			if (p < PassCount && m_framesRan[p] == 0) {
				v.clear();
				continue; // the pass never ran: left out
			}
			const Summary s = summarise(v);
			if (p < PassCount) {
				std::snprintf(line, sizeof line, " %s %.3f/%.3f/%.2f (%zu)", kNames[p], s.mean, s.p95, s.max, m_framesRan[p]);
				m_framesRan[p] = 0;
			} else {
				std::snprintf(line, sizeof line, " %s %.3f/%.3f/%.2f", kNames[p], s.mean, s.p95, s.max);
			}
			report += line;
		}
		const Summary t = summarise(m_totals);
		std::snprintf(line, sizeof line, " timed %.3f/%.3f/%.2f; static atlas drawn %zu of %zu frames", t.mean, t.p95, t.max,
			m_counts[StaticAtlasDrawn], frames);
		report += line;
		m_counts = {};
		m_windowStart = nowNs;
		return report;
	}

private:
	struct Summary {
		double mean = 0, p95 = 0, max = 0;
	};

	// Mean, 95th percentile and max in ms; empties `v`.
	static Summary summarise(std::vector<uint64_t>& v)
	{
		Summary s;
		if (v.empty()) {
			return s;
		}
		double sum = 0;
		for (const uint64_t x : v) {
			sum += static_cast<double>(x);
		}
		const size_t at = std::min(v.size() - 1, v.size() * 95 / 100);
		const uint64_t most = *std::max_element(v.begin(), v.end());
		std::nth_element(v.begin(), v.begin() + static_cast<std::ptrdiff_t>(at), v.end());
		s.mean = sum / static_cast<double>(v.size()) / 1e6;
		s.p95 = static_cast<double>(v[at]) / 1e6;
		s.max = static_cast<double>(most) / 1e6;
		v.clear();
		return s;
	}

	// Submits `commands` and waits for it: the time from the submit to the fence.
	uint64_t timeSubmit(SDL_GPUCommandBuffer* commands)
	{
		const uint64_t start = now();
		SDL_GPUFence* fence = SDL_SubmitGPUCommandBufferAndAcquireFence(commands);
		if (!fence) {
			return 0;
		}
		SDL_WaitForGPUFences(m_device, true, &fence, 1);
		const uint64_t ns = now() - start;
		SDL_ReleaseGPUFence(m_device, fence);
		return ns;
	}

	void end(SDL_GPUCommandBuffer* commands, Pass pass)
	{
		m_frame[pass] += timeSubmit(commands);
		++m_ran[pass];
	}

	SDL_GPUCommandBuffer* stop()
	{
		SDL_GPUCommandBuffer* main = m_main;
		m_main = nullptr;
		m_current = nullptr;
		return main;
	}

	uint64_t m_interval;
	SDL_GPUDevice* m_device = nullptr;
	SDL_GPUCommandBuffer* m_main = nullptr; // set while the frame's passes are timed
	SDL_GPUCommandBuffer* m_current = nullptr; // the stats' buffer being recorded into
	std::array<uint64_t, PassCount + 1> m_frame {}; // this frame's time a pass; [PassCount] the overhead
	std::array<uint64_t, PassCount> m_ran {};      // this frame's segments a pass
	std::array<std::vector<uint64_t>, PassCount + 1> m_samples;
	std::array<size_t, PassCount> m_framesRan {};
	std::vector<uint64_t> m_totals;
	std::array<size_t, CountCount> m_counts {};
	uint64_t m_windowStart = 0;
	uint32_t m_width = 0, m_height = 0;
};

} // namespace dice::hfe::render
