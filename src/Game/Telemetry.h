// The round's telemetry (--telemetry): what bots, vehicles and damage did, as
// one JSON object a line in a file of its own. It only watches: nothing here
// is read by the game, and without a recorder a hook is one pointer test.
// The game's thread only fills blocks of text; a thread of its own writes them.
// The format is in docs/telemetry.md. Not retail.
#pragma once

#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

namespace dice::hfe::telemetry {

enum class Category : uint32_t { AiNavigation = 1, Vehicle = 2, Damage = 4, AiCombat = 8, Spawn = 16, AiAntiAir = 32, AiBailOut = 64 };

struct Settings {
	uint32_t categories = 0; // Category bits
	int every = 30;          // ticks between two samples of the same thing
	// The filter: an event passes when its subject has one of the values of
	// each kind given. Empty: no such condition.
	std::vector<int64_t> players, objects, teams;
	std::vector<std::string> types; // template names, lower case; a last * for any end
	std::string filter;             // as given, for the file's first line
};

// "ai.navigation,vehicle": false, with why in `error`, for anything else.
bool parseCategories(const std::string& text, Settings& settings, std::string& error);
// "team=1,type=eu_heavy*": player, object, team, type.
bool parseFilter(const std::string& text, Settings& settings, std::string& error);

// What an event is about, for the filter.
struct Subject {
	int player = -1;     // -1: none
	uint32_t object = 0; // 0: none
	int team = 0;
	std::string_view type; // the object's template
};

// Why an armour loses hit points, from the place that takes them.
struct DamageCause {
	const char* kind = "unknown";
	std::string_view projectile {}; // the round's template, empty without one
	std::string_view weapon {};     // what fired it, where the round knows
	uint32_t source = 0;            // the object that struck or blew up, 0 for none
};

// What the round was started with, for the first line.
struct Conditions {
	std::string level, mode;
	int size = 0;
	bool enhanced = false;
	uint32_t worldSeed = 0, aiSeed = 0, spawnSeed = 0;
	std::string disabled; // --lab-disable's; said only when there are any
};

class Recorder {
public:
	explicit Recorder(Settings settings);
	// Without finish() the file keeps no last line, so it reads as cut.
	~Recorder();
	Recorder(const Recorder&) = delete;
	Recorder& operator=(const Recorder&) = delete;

	// Makes the file, which mustn't be there yet, and writes the first line.
	bool open(const std::string& path, const Conditions& conditions, uint32_t tick);
	bool on(Category category) const { return (m_on & static_cast<uint32_t>(category)) != 0; }
	bool sampleDue(uint32_t tick) const { return tick % static_cast<uint32_t>(m_settings.every) == 0; }
	bool wants(Category category, const Subject& subject) const;
	// The last line, with the count of those before it, or "incomplete" with why it was given up.
	// Waits until all is written, but no longer than closeLimit unless `waits`; false when anything of the file was lost.
	bool finish(uint32_t tick, const char* reason);
	bool failed() const { return m_failed; }

	// One line, begun by event() and written as it goes out of scope; one at
	// a time. Left empty by the filter it takes the fields and drops them.
	class Event {
	public:
		Event(Recorder* recorder, const char* category, const char* name, uint32_t tick);
		~Event();
		Event(const Event&) = delete;
		Event& operator=(const Event&) = delete;
		explicit operator bool() const { return m_recorder != nullptr; }
		Event& integer(const char* key, int64_t value);
		Event& real(const char* key, double value); // null when it isn't finite
		Event& flag(const char* key, bool value);
		Event& text(const char* key, std::string_view value); // null when empty
		Event& none(const char* key);
		Event& id(const char* key, int id) { return id < 0 ? none(key) : integer(key, id); }         // null below 0
		Event& object(const char* key, uint32_t id) { return id == 0 ? none(key) : integer(key, id); } // null for 0
		Event& raw(const char* key, std::string_view json); // JSON made by the caller

	private:
		void key(const char* name);
		Recorder* m_recorder;
	};
	Event event(Category category, const char* name, uint32_t tick, const Subject& subject);
	// A line about the recording itself: neither a category nor the filter holds it back.
	Event note(const char* name, uint32_t tick) { return Event(m_writer && !m_failed ? this : nullptr, "telemetry", name, tick); }

	static constexpr size_t kBuffer = 64 * 1024; // a block, handed to the writer when full
	static constexpr size_t kBlocks = 64;        // that may wait for the writer: 4 MB
	uint64_t maxBytes = 1ull << 30;              // a file larger than this is given up
	// With no room for another block: false gives the recording up and the game goes on,
	// true waits for the disk (a headless round, which nobody plays).
	bool waits = false;
	// How long the end may take without `waits`. A writer whose disk doesn't answer by then is left
	// behind: it owns all it touches, writes no further block and ends when the disk lets it go.
	std::chrono::milliseconds closeLimit {5000};
	// One left behind at most: while it is there, open() makes no other.
	static bool writerLeftBehind();
	std::mutex* holdWriter = nullptr; // the tests' slow disk: taken for each block; set before open()

private:
	struct Writer; // all that the writer's thread touches, shared with it
	void handOver();
	bool close();
	void fail(const char* why);

	Settings m_settings;
	uint32_t m_on = 0;
	std::shared_ptr<Writer> m_writer; // while the file is open
	std::thread m_thread;
	bool m_ending = false;
	std::chrono::steady_clock::time_point m_deadline; // for the end
	std::string m_path;
	std::string m_buffer;
	uint64_t m_lines = 0, m_bytes = 0;
	uint64_t m_linesHanded = 0; // of m_lines, those the writer has
	bool m_failed = false;
	std::string m_why;
};

// Makes `recorder` with its file for one round. Where the file can't be made, a round in a window goes on
// without: true, and no recorder. A headless one was run for its recording: false, it mustn't be played.
bool openForRound(std::optional<Recorder>& recorder, const Settings& settings, bool window, const std::string& path,
	const Conditions& conditions, uint32_t tick);

const char* nameOf(Category category);

} // namespace dice::hfe::telemetry
