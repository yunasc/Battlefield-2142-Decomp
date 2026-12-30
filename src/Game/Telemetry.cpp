#include "Telemetry.h"

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdio>
#include <cstring>
#include <utility>

namespace dice::hfe::telemetry {

namespace {

constexpr Category kCategories[] = {Category::AiNavigation, Category::Vehicle, Category::Damage, Category::AiCombat, Category::Spawn,
	Category::AiAntiAir, Category::AiBailOut};

char lower(char c) { return c >= 'A' && c <= 'Z' ? static_cast<char>(c - 'A' + 'a') : c; }

// `wanted` in lower case, a last * for any end.
bool matches(std::string_view wanted, std::string_view type)
{
	const bool open = wanted.back() == '*';
	const size_t size = wanted.size() - (open ? 1 : 0);
	return !type.empty() && (open ? type.size() >= size : type.size() == size)
		&& std::equal(wanted.begin(), wanted.begin() + static_cast<std::ptrdiff_t>(size), type.begin(), [](char a, char b) { return a == lower(b); });
}

std::vector<std::string> parts(const std::string& text)
{
	std::vector<std::string> out;
	size_t from = 0;
	while (true) {
		const size_t comma = text.find(',', from);
		out.push_back(text.substr(from, comma == std::string::npos ? comma : comma - from));
		if (comma == std::string::npos) {
			return out;
		}
		from = comma + 1;
	}
}

bool wholeNumber(const std::string& text, int64_t& value)
{
	if (text.empty() || text.size() > 10) {
		return false;
	}
	value = 0;
	for (const char c : text) {
		if (c < '0' || c > '9') {
			return false;
		}
		value = value * 10 + (c - '0');
	}
	return true;
}

// The game's texts are Latin-1: every byte outside ASCII is its code point.
void appendQuoted(std::string& out, std::string_view text)
{
	out += '"';
	for (const char c : text) {
		const unsigned byte = static_cast<unsigned char>(c);
		if (c == '"' || c == '\\') {
			out += '\\';
			out += c;
		} else if (byte < 0x20 || byte > 0x7e) {
			char code[8];
			std::snprintf(code, sizeof code, "\\u%04x", byte);
			out += code;
		} else {
			out += c;
		}
	}
	out += '"';
}

template <typename T, typename U>
bool allows(const std::vector<T>& wanted, U value)
{
	return wanted.empty() || std::find(wanted.begin(), wanted.end(), static_cast<T>(value)) != wanted.end();
}

} // namespace

namespace {
std::atomic<bool> g_leftBehind {false}; // a writer that close() gave up and that hasn't ended yet
}

struct Recorder::Writer {
	std::FILE* file = nullptr; // the thread's alone once it runs, its closing too
	std::mutex* hold = nullptr;
	// A ring with one thread at each end and no lock: the game fills the block
	// at `queued`, the writer empties the one at `written`.
	std::vector<std::string> blocks;
	std::atomic<size_t> queued {0}, written {0};
	std::atomic<int> error {0}; // errno; the writer drops everything after it
	std::atomic<bool> closing {false};
	std::atomic<bool> abandoned {false}; // nobody waits for it any more: it writes nothing further
	bool done = false;                   // under the mutex
	std::mutex mutex;
	std::condition_variable wake, ended;

	void run();
};

const char* nameOf(Category category)
{
	switch (category) {
	case Category::AiNavigation: return "ai.navigation";
	case Category::Vehicle: return "vehicle";
	case Category::Damage: return "damage";
	case Category::AiCombat: return "ai.combat";
	case Category::Spawn: return "spawn";
	case Category::AiAntiAir: return "ai.anti_air";
	case Category::AiBailOut: return "ai.bail_out";
	}
	return "";
}

bool parseCategories(const std::string& text, Settings& settings, std::string& error)
{
	uint32_t bits = 0;
	for (const std::string& part : parts(text)) {
		const auto found = std::find_if(std::begin(kCategories), std::end(kCategories), [&](Category c) { return part == nameOf(c); });
		if (found == std::end(kCategories)) {
			error = "no category \"" + part + "\" (ai.navigation, vehicle, damage, ai.combat, spawn, ai.anti_air, ai.bail_out)";
			return false;
		}
		bits |= static_cast<uint32_t>(*found);
	}
	settings.categories = bits;
	return true;
}

bool parseFilter(const std::string& text, Settings& settings, std::string& error)
{
	Settings parsed = settings;
	parsed.players.clear();
	parsed.objects.clear();
	parsed.teams.clear();
	parsed.types.clear();
	for (const std::string& part : parts(text)) {
		const size_t equals = part.find('=');
		const std::string kind = part.substr(0, equals);
		const std::string value = equals == std::string::npos ? std::string() : part.substr(equals + 1);
		int64_t number = 0;
		if (kind == "type" && !value.empty()) {
			std::string& type = parsed.types.emplace_back(value);
			std::transform(type.begin(), type.end(), type.begin(), lower);
		} else if (kind == "player" && wholeNumber(value, number)) {
			parsed.players.push_back(number);
		} else if (kind == "object" && wholeNumber(value, number)) {
			parsed.objects.push_back(number);
		} else if (kind == "team" && wholeNumber(value, number) && number <= 2) {
			parsed.teams.push_back(number);
		} else {
			error = "\"" + part + "\" is none of player=<id>, object=<id>, team=<0-2>, type=<template name, a last * for any end>";
			return false;
		}
	}
	parsed.filter = text;
	settings = std::move(parsed);
	return true;
}

Recorder::Recorder(Settings settings) : m_settings(std::move(settings)) { m_settings.every = std::max(1, m_settings.every); }

Recorder::~Recorder()
{
	if (m_writer) {
		close(); // what there is, without a last line
	}
}

bool Recorder::open(const std::string& path, const Conditions& conditions, uint32_t tick)
{
	m_path = path;
	if (writerLeftBehind()) {
		fail("the last recording's disk still doesn't answer");
		return false;
	}
	std::FILE* file = std::fopen(path.c_str(), "wbx");
	if (!file) {
		fail(std::strerror(errno));
		return false;
	}
	std::setvbuf(file, nullptr, _IONBF, 0); // the blocks are the buffer
	m_buffer.reserve(kBuffer + 4096);
	m_writer = std::make_shared<Writer>();
	m_writer->file = file;
	m_writer->hold = holdWriter;
	m_writer->blocks.resize(kBlocks);
	for (std::string& block : m_writer->blocks) {
		block.reserve(kBuffer + 4096); // here, so that no tick has to
	}
	m_thread = std::thread([writer = m_writer] { writer->run(); });
	m_on = m_settings.categories;
	std::string categories = "[";
	for (const Category category : kCategories) {
		if (on(category)) {
			categories += categories.size() > 1 ? "," : "";
			appendQuoted(categories, nameOf(category));
		}
	}
	Event begin = note("begin", tick);
	begin.integer("v", 1).integer("hz", 30).raw("categories", categories + "]")
		.integer("every", m_settings.every).text("filter", m_settings.filter)
		.text("level", conditions.level).text("mode", conditions.mode).integer("size", conditions.size)
		.flag("enhanced", conditions.enhanced).integer("world_seed", conditions.worldSeed)
		.integer("ai_seed", conditions.aiSeed).integer("spawn_seed", conditions.spawnSeed);
	if (!conditions.disabled.empty()) {
		begin.text("disabled", conditions.disabled);
	}
	return true;
}

bool Recorder::wants(Category category, const Subject& subject) const
{
	if (!on(category)) {
		return false;
	}
	if (m_settings.filter.empty()) {
		return true;
	}
	if (!allows(m_settings.players, subject.player) || !allows(m_settings.objects, subject.object)
		|| !allows(m_settings.teams, subject.team)) {
		return false;
	}
	return m_settings.types.empty() || std::any_of(m_settings.types.begin(), m_settings.types.end(), [&](const std::string& wanted) {
		return matches(wanted, subject.type);
	});
}

Recorder::Event Recorder::event(Category category, const char* name, uint32_t tick, const Subject& subject)
{
	return Event(wants(category, subject) ? this : nullptr, nameOf(category), name, tick);
}

bool openForRound(std::optional<Recorder>& recorder, const Settings& settings, bool window, const std::string& path,
	const Conditions& conditions, uint32_t tick)
{
	recorder.emplace(settings);
	recorder->waits = !window; // in a window the game never waits for the disk
	if (recorder->open(path, conditions, tick)) {
		return true;
	}
	recorder.reset();
	if (window) {
		std::fprintf(stderr, "telemetry: this round goes on without a recording\n");
	}
	return window;
}

bool Recorder::writerLeftBehind() { return g_leftBehind; }

bool Recorder::finish(uint32_t tick, const char* reason)
{
	if (!m_writer) {
		return false;
	}
	m_ending = true; // the round is over
	m_deadline = std::chrono::steady_clock::now() + closeLimit;
	if (!m_failed) {
		note("end", tick).text("reason", reason).integer("lines", static_cast<int64_t>(m_lines));
	}
	if (m_failed) { // what the writer has is whole up to here; say that it isn't all
		Event(this, "telemetry", "incomplete", tick).text("why", m_why);
	}
	return close();
}

// The buffer to the writer, an empty one back. On the game's thread: no lock, no
// allocation, no file.
void Recorder::handOver()
{
	Writer& w = *m_writer;
	if (const int error = w.error.load()) {
		fail(std::strerror(error));
		return;
	}
	const size_t queued = w.queued.load(std::memory_order_relaxed);
	while (queued - w.written.load(std::memory_order_acquire) == kBlocks) {
		if (!waits && (!m_ending || std::chrono::steady_clock::now() >= m_deadline)) {
			fail("the disk is too slow");
			return;
		}
		std::this_thread::sleep_for(std::chrono::milliseconds(1));
	}
	w.blocks[queued % kBlocks].swap(m_buffer);
	w.queued.store(queued + 1, std::memory_order_release);
	m_linesHanded = m_lines;
	w.wake.notify_one();
}

// The writer's thread.
void Recorder::Writer::run()
{
	for (size_t at = 0; !abandoned.load();) {
		const bool last = closing.load(); // before the look at the queue: nothing comes after it
		if (at == queued.load(std::memory_order_acquire)) {
			if (last) {
				break;
			}
			// handOver() takes no lock, so its call may be missed: then the time limit wakes.
			std::unique_lock<std::mutex> lock(mutex);
			wake.wait_for(lock, std::chrono::milliseconds(50), [&] { return closing.load() || at != queued.load(); });
			continue;
		}
		std::string& block = blocks[at % kBlocks];
		if (hold) {
			const std::lock_guard<std::mutex> held(*hold);
		}
		if (error.load() == 0 && !abandoned.load()) {
			errno = 0;
			if (std::fwrite(block.data(), 1, block.size(), file) != block.size()) {
				error = errno ? errno : EIO;
			}
		}
		block.clear();
		written.store(++at, std::memory_order_release);
	}
	errno = 0;
	if (std::fclose(file) != 0 && error.load() == 0) {
		error = errno ? errno : EIO;
	}
	const std::lock_guard<std::mutex> lock(mutex);
	done = true;
	if (abandoned.load()) {
		g_leftBehind = false;
	}
	ended.notify_one();
}

// The rest to the writer, its end, the file's end; whether the file is whole.
bool Recorder::close()
{
	if (!m_ending) {
		m_ending = true;
		m_deadline = std::chrono::steady_clock::now() + closeLimit;
	}
	if (!m_buffer.empty()) {
		handOver();
	}
	m_on = 0;
	const std::shared_ptr<Writer> writer = std::move(m_writer);
	{
		std::unique_lock<std::mutex> lock(writer->mutex);
		writer->closing = true;
		writer->wake.notify_one();
		const auto done = [&] { return writer->done; };
		if (waits) {
			writer->ended.wait(lock, done);
		} else if (!writer->ended.wait_until(lock, m_deadline, done)) {
			writer->abandoned = true;
			g_leftBehind = true;
		}
	}
	if (writer->abandoned.load()) {
		m_thread.detach();
		fail("the disk doesn't answer");
		return false;
	}
	m_thread.join();
	if (const int error = writer->error.load()) {
		fail(std::strerror(error));
	}
	return !m_failed;
}

void Recorder::fail(const char* why)
{
	if (!m_failed) {
		std::fprintf(stderr, "telemetry: %s: %s; the recording is not whole\n", m_path.c_str(), why);
		m_why = why;
	}
	m_failed = true;
	m_on = 0;
	m_buffer.clear();
	m_lines = m_linesHanded;
}

Recorder::Event::Event(Recorder* recorder, const char* category, const char* name, uint32_t tick) : m_recorder(recorder)
{
	if (m_recorder) {
		m_recorder->m_buffer += "{\"n\":";
		m_recorder->m_buffer += std::to_string(m_recorder->m_lines);
		integer("t", tick).text("c", category).text("e", name);
	}
}

Recorder::Event::~Event()
{
	if (!m_recorder) {
		return;
	}
	Recorder& r = *m_recorder;
	r.m_buffer += "}\n";
	++r.m_lines;
	if (r.m_buffer.size() >= kBuffer) {
		r.m_bytes += r.m_buffer.size();
		if (r.m_bytes > r.maxBytes) {
			r.fail("larger than allowed");
		} else {
			r.handOver();
		}
	}
}

void Recorder::Event::key(const char* name)
{
	m_recorder->m_buffer += ",\"";
	m_recorder->m_buffer += name;
	m_recorder->m_buffer += "\":";
}

Recorder::Event& Recorder::Event::integer(const char* name, int64_t value)
{
	if (m_recorder) {
		key(name);
		m_recorder->m_buffer += std::to_string(value);
	}
	return *this;
}

Recorder::Event& Recorder::Event::real(const char* name, double value)
{
	if (!std::isfinite(value)) {
		return none(name);
	}
	if (m_recorder) {
		key(name);
		char text[32];
		std::snprintf(text, sizeof text, "%.7g", value);
		m_recorder->m_buffer += text;
	}
	return *this;
}

Recorder::Event& Recorder::Event::flag(const char* name, bool value)
{
	return raw(name, value ? "true" : "false");
}

Recorder::Event& Recorder::Event::text(const char* name, std::string_view value)
{
	if (value.empty()) {
		return none(name);
	}
	if (m_recorder) {
		key(name);
		appendQuoted(m_recorder->m_buffer, value);
	}
	return *this;
}

Recorder::Event& Recorder::Event::none(const char* name)
{
	return raw(name, "null");
}

Recorder::Event& Recorder::Event::raw(const char* name, std::string_view json)
{
	if (m_recorder) {
		key(name);
		m_recorder->m_buffer += json;
	}
	return *this;
}

} // namespace dice::hfe::telemetry
