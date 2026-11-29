// BF2142_GPU_PASS_STATS (src/Render/GpuPassStats.h): each pass recorded into a
// command buffer of its own, submitted and timed, the rest of the frame back
// in the frame's own buffer, and the report naming only the passes that ran.
#include "Render/GpuPassStats.h"
#include "TestMain.h"

#include <SDL3/SDL.h>

#include <cstring>
#include <string>

using dice::hfe::render::GpuPassStats;

TEST(GpuPassStats_OffLeavesTheFrameAlone)
{
	CHECK(GpuPassStats::intervalFrom(nullptr) == 0.0);
	CHECK(GpuPassStats::intervalFrom("") == 0.0);
	CHECK(GpuPassStats::intervalFrom("0") == 0.0);
	CHECK(GpuPassStats::intervalFrom("-3") == 0.0);
	CHECK(GpuPassStats::intervalFrom("yes") == 5.0);
	CHECK(GpuPassStats::intervalFrom("2.5") == 2.5);

	GpuPassStats off(0);
	CHECK(!off.enabled());
	auto* main = reinterpret_cast<SDL_GPUCommandBuffer*>(&off); // never used as a buffer while off
	CHECK(off.begin(nullptr, main) == main);
	CHECK(off.split(main, GpuPassStats::Shadows) == main);
	CHECK(off.finish(main, GpuPassStats::World) == main);
	CHECK(off.abandon(main) == main);
	off.count(GpuPassStats::StaticAtlasDrawn);
	CHECK(off.endFrame(640, 480).empty());
}

TEST(GpuPassStats_TimesEachPassInItsOwnBuffer)
{
	if (!SDL_Init(SDL_INIT_VIDEO)) {
		return; // no display (SDL_VIDEO_DRIVER=offscreen runs it headless)
	}
	SDL_GPUDevice* device = SDL_CreateGPUDevice(SDL_GPU_SHADERFORMAT_SPIRV | SDL_GPU_SHADERFORMAT_MSL, false, nullptr);
	if (!device) {
		return; // no GPU here
	}
	SDL_GPUTextureCreateInfo info {};
	info.type = SDL_GPU_TEXTURETYPE_2D;
	info.format = SDL_GPU_TEXTUREFORMAT_R8G8B8A8_UNORM;
	info.usage = SDL_GPU_TEXTUREUSAGE_COLOR_TARGET | SDL_GPU_TEXTUREUSAGE_SAMPLER;
	info.width = 4;
	info.height = 4;
	info.layer_count_or_depth = 1;
	info.num_levels = 1;
	SDL_GPUTexture* texture = SDL_CreateGPUTexture(device, &info);
	SDL_GPUTransferBufferCreateInfo download {};
	download.usage = SDL_GPU_TRANSFERBUFFERUSAGE_DOWNLOAD;
	download.size = 4 * 4 * 4;
	SDL_GPUTransferBuffer* readback = SDL_CreateGPUTransferBuffer(device, &download);
	CHECK(texture && readback);

	GpuPassStats stats(1e-9); // a report every frame after the first
	for (int frame = 0; frame < 2; ++frame) {
		SDL_GPUCommandBuffer* main = SDL_AcquireGPUCommandBuffer(device);
		SDL_GPUCommandBuffer* commands = stats.begin(device, main);
		CHECK(commands != main);
		CHECK(stats.active());
		// "shadows": clears the texture red in the stats' own buffer.
		SDL_GPUColorTargetInfo target {};
		target.texture = texture;
		target.load_op = SDL_GPU_LOADOP_CLEAR;
		target.store_op = SDL_GPU_STOREOP_STORE;
		target.clear_color = {1.0f, 0.0f, 0.0f, 1.0f};
		SDL_EndGPURenderPass(SDL_BeginGPURenderPass(commands, &target, 1, nullptr));
		commands = stats.split(commands, GpuPassStats::Shadows);
		CHECK(commands != main);
		commands = stats.split(commands, GpuPassStats::Cascades); // empty
		stats.count(GpuPassStats::StaticAtlasDrawn);
		commands = stats.finish(commands, GpuPassStats::World);
		CHECK(commands == main);
		CHECK(!stats.active());
		CHECK(stats.split(commands, GpuPassStats::Taa) == main); // after finish: the frame's own buffer, untimed
		// The rest of the frame, in its own buffer, sees the timed pass's work.
		SDL_GPUCopyPass* copy = SDL_BeginGPUCopyPass(main);
		SDL_GPUTextureRegion region {};
		region.texture = texture;
		region.w = 4;
		region.h = 4;
		region.d = 1;
		SDL_GPUTextureTransferInfo to {};
		to.transfer_buffer = readback;
		SDL_DownloadFromGPUTexture(copy, &region, &to);
		SDL_EndGPUCopyPass(copy);
		SDL_GPUFence* fence = SDL_SubmitGPUCommandBufferAndAcquireFence(main);
		CHECK(fence);
		SDL_WaitForGPUFences(device, true, &fence, 1);
		SDL_ReleaseGPUFence(device, fence);
		const auto* pixels = static_cast<const unsigned char*>(SDL_MapGPUTransferBuffer(device, readback, false));
		CHECK(pixels && pixels[0] == 255 && pixels[1] == 0 && pixels[2] == 0 && pixels[63] == 255);
		SDL_UnmapGPUTransferBuffer(device, readback);

		const std::string report = stats.endFrame(4, 4);
		if (frame == 0) {
			CHECK(report.empty()); // the window opens
			continue;
		}
		CHECK(report.rfind("gpu-pass-stats: 4x4, 2 frames;", 0) == 0);
		CHECK(report.find(" shadows ") != std::string::npos);
		CHECK(report.find(" cascades ") != std::string::npos);
		CHECK(report.find(" world ") != std::string::npos);
		CHECK(report.find(" overhead ") != std::string::npos);
		CHECK(report.find(" (2)") != std::string::npos);
		CHECK(report.find(" ao ") == std::string::npos); // never ran: left out
		CHECK(report.find(" taa ") == std::string::npos);
		CHECK(report.find("static atlas drawn 2 of 2 frames") != std::string::npos);
	}

	// The world pass in the swapchain: abandoned, the frame's own buffer back.
	SDL_GPUCommandBuffer* main = SDL_AcquireGPUCommandBuffer(device);
	SDL_GPUCommandBuffer* commands = stats.begin(device, main);
	commands = stats.split(commands, GpuPassStats::Shadows);
	CHECK(stats.abandon(commands) == main);
	CHECK(!stats.active());
	CHECK(SDL_SubmitGPUCommandBuffer(main));
	CHECK(stats.endFrame(4, 4).find(" shadows ") != std::string::npos); // the passes before it still count
	// A frame that never reached finish: endFrame submits the stats' buffer itself.
	main = SDL_AcquireGPUCommandBuffer(device);
	commands = stats.begin(device, main);
	CHECK(commands != main);
	CHECK(stats.endFrame(4, 4).find("shadows") == std::string::npos); // no pass ended in this report's frame
	CHECK(!stats.active());
	CHECK(SDL_SubmitGPUCommandBuffer(main));
	SDL_WaitForGPUIdle(device);

	SDL_ReleaseGPUTransferBuffer(device, readback);
	SDL_ReleaseGPUTexture(device, texture);
	SDL_DestroyGPUDevice(device);
}
