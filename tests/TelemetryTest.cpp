// The telemetry's file (src/Game/Telemetry.h); what is written into it by the
// world and the bots is in GameWorldTest.cpp and BotsTest.cpp.
#include "TelemetryFile.h"
#include "TestMain.h"

#include <chrono>
#include <cmath>
#include <limits>
#include <mutex>
#include <optional>
#include <thread>

using namespace dice::hfe;
using telemetry::Category;

namespace {

telemetry::Settings settingsFor(const std::string& categories, const std::string& filter = {})
{
	telemetry::Settings settings;
	std::string error;
	CHECK(telemetry::parseCategories(categories, settings, error));
	CHECK(filter.empty() || telemetry::parseFilter(filter, settings, error));
	return settings;
}

} // namespace

TEST(Telemetry_OptionsAreStrict)
{
	telemetry::Settings settings;
	std::string error;
	CHECK(telemetry::parseCategories("ai.navigation,vehicle,damage", settings, error));
	CHECK(settings.categories == 7u);
	for (const char* bad : {"", "vehicles", "vehicle,", "vehicle, damage", "all"}) {
		CHECK(!telemetry::parseCategories(bad, settings, error) && !error.empty());
	}
	CHECK(settings.categories == 7u);
	CHECK(telemetry::parseFilter("team=1,player=3,player=4,type=EU_heavy*", settings, error));
	CHECK(settings.players == (std::vector<int64_t> {3, 4}) && settings.teams == std::vector<int64_t> {1});
	CHECK(settings.types == std::vector<std::string> {"eu_heavy*"});
	for (const char* bad : {"", "team", "team=", "team=3", "team=x", "player=-1", "kind=1", "type=", "team=1,"}) {
		CHECK(!telemetry::parseFilter(bad, settings, error));
	}
}

TEST(Telemetry_AWholeFile)
{
	TelemetryFile file;
	telemetry::Recorder out(settingsFor("vehicle,spawn"));
	telemetry::Conditions conditions;
	conditions.level = "Camp_Gibraltar";
	conditions.mode = "gpm_sp";
	conditions.size = 32;
	conditions.worldSeed = 1;
	conditions.aiSeed = 42;
	conditions.spawnSeed = 42;
	CHECK(out.open(file.path.string(), conditions, 0));
	CHECK(out.on(Category::Vehicle) && !out.on(Category::Damage));
	out.event(Category::Damage, "hit", 1, {}).integer("x", 1); // not asked for
	out.event(Category::Vehicle, "state", 2, {}).id("a", -1).id("b", 0).object("c", 0).object("d", 7).real("e", 1.5)
		.real("f", std::nan("")).real("g", std::numeric_limits<float>::infinity()).flag("h", true).text("i", "a\"\\\n\xe9").text("j", "");
	CHECK(out.finish(3, "time"));
	const std::vector<std::string> lines = file.lines();
	CHECK(lines.size() == 3);
	CHECK(lines[0] == "{\"n\":0,\"t\":0,\"c\":\"telemetry\",\"e\":\"begin\",\"v\":1,\"hz\":30,\"categories\":[\"vehicle\",\"spawn\"],"
		"\"every\":30,\"filter\":null,\"level\":\"Camp_Gibraltar\",\"mode\":\"gpm_sp\",\"size\":32,\"enhanced\":false,"
		"\"world_seed\":1,\"ai_seed\":42,\"spawn_seed\":42}");
	CHECK(lines[1] == "{\"n\":1,\"t\":2,\"c\":\"vehicle\",\"e\":\"state\",\"a\":null,\"b\":0,\"c\":null,\"d\":7,\"e\":1.5,"
		"\"f\":null,\"g\":null,\"h\":true,\"i\":\"a\\\"\\\\\\u000a\\u00e9\",\"j\":null}");
	CHECK(lines[2] == "{\"n\":2,\"t\":3,\"c\":\"telemetry\",\"e\":\"end\",\"reason\":\"time\",\"lines\":2}");
	out.event(Category::Vehicle, "state", 4, {}); // over: nothing more
	CHECK(file.lines().size() == 3);
}

TEST(Telemetry_FilterTakesTheSubject)
{
	telemetry::Recorder out(settingsFor("vehicle", "team=1,team=2,type=eu_heavy*,type=as_fav"));
	TelemetryFile file;
	CHECK(out.open(file.path.string(), {}, 0));
	CHECK(out.wants(Category::Vehicle, {-1, 5, 2, "EU_Heavy_mech"}));
	CHECK(out.wants(Category::Vehicle, {-1, 5, 1, "as_fav"}));
	CHECK(!out.wants(Category::Vehicle, {-1, 5, 1, "as_fav_2"}));
	CHECK(!out.wants(Category::Vehicle, {-1, 5, 0, "eu_heavy_mech"}));
	CHECK(!out.wants(Category::Vehicle, {-1, 5, 1, ""}));
	CHECK(!out.wants(Category::Damage, {-1, 5, 1, "as_fav"}));
	CHECK(out.note("start", 0)); // about the recording: always
}

TEST(Telemetry_BlocksKeepTheirOrder)
{
	TelemetryFile file;
	telemetry::Recorder out(settingsFor("spawn"));
	CHECK(out.open(file.path.string(), {}, 0));
	out.event(Category::Spawn, "x", 1, {});
	CHECK(std::filesystem::file_size(file.path) == 0); // no write for one event
	constexpr int count = 5000;
	for (int i = 0; i < count; ++i) {
		out.event(Category::Spawn, "x", 1, {}).integer("i", i);
	}
	CHECK(out.finish(2, "time"));
	const std::vector<std::string> lines = file.lines();
	CHECK(lines.size() == count + 3);
	for (size_t i = 0; i < lines.size(); ++i) {
		CHECK(lines[i].rfind("{\"n\":" + std::to_string(i) + ",", 0) == 0);
	}
}

// What went wrong shows: no last line, and finish() says so.
TEST(Telemetry_AnUnfinishedFileHasNoEnd)
{
	TelemetryFile file;
	{
		telemetry::Recorder out(settingsFor("spawn"));
		CHECK(out.open(file.path.string(), {}, 0));
		out.event(Category::Spawn, "x", 1, {});
	}
	CHECK(file.lines().size() == 2 && file.with({"\"e\":\"end\""}).empty());

	telemetry::Recorder again(settingsFor("spawn"));
	CHECK(!again.open(file.path.string(), {}, 0)); // the file is there: left alone
	CHECK(again.failed() && !again.on(Category::Spawn) && !again.finish(1, "time"));
	CHECK(file.lines().size() == 2);

	file.remove();
	telemetry::Recorder large(settingsFor("spawn"));
	large.maxBytes = 100;
	CHECK(large.open(file.path.string(), {}, 0));
	for (int i = 0; i < 5000; ++i) {
		large.event(Category::Spawn, "x", 1, {});
	}
	CHECK(large.failed() && !large.finish(1, "time"));
	CHECK(file.with({"\"e\":\"end\""}).empty());
	CHECK(file.with({"\"e\":\"incomplete\",\"why\":\"larger than allowed\""}).size() == 1);
}

// A disk that stands still: the game isn't held up, the recording is given up and says so.
TEST(Telemetry_AFullQueueNeverWaits)
{
	TelemetryFile file;
	std::mutex disk;
	telemetry::Recorder out(settingsFor("spawn"));
	out.holdWriter = &disk;
	CHECK(out.open(file.path.string(), {}, 0));
	int written = 0;
	{
		// Held to the end of the loop: were there a wait for room, it would never end.
		const std::lock_guard<std::mutex> stands(disk);
		for (; written < 1000000 && !out.failed(); ++written) {
			out.event(Category::Spawn, "x", 1, {}).integer("i", written);
		}
		CHECK(out.failed() && !out.on(Category::Spawn));
		CHECK(std::filesystem::file_size(file.path) == 0);
		out.event(Category::Spawn, "x", 2, {}); // stopped: nothing more is gathered
	}
	CHECK(!out.finish(3, "closed"));
	const std::vector<std::string> lines = file.lines();
	CHECK(lines.size() > 2 && lines.size() <= static_cast<size_t>(written) + 1);
	for (size_t i = 0; i < lines.size(); ++i) {
		CHECK(lines[i].rfind("{\"n\":" + std::to_string(i) + ",", 0) == 0); // whole as far as it goes
	}
	CHECK(lines.back().find("\"t\":3,\"c\":\"telemetry\",\"e\":\"incomplete\",\"why\":\"the disk is too slow\"}") != std::string::npos);
	CHECK(file.with({"\"e\":\"end\""}).empty());
}

// The disk still stands still at the end: closing the game takes no longer than the limit, and what
// the writer left behind does later can't make the file look whole.
TEST(Telemetry_AHungDiskDoesNotHoldTheEnd)
{
	for (const bool full : {false, true}) {
		for (const bool finished : {true, false}) { // by finish(), or by the destructor alone
			TelemetryFile file, next;
			std::mutex disk;
			std::unique_lock<std::mutex> stands(disk);
			const auto elapsed = [from = std::chrono::steady_clock::now()] { return std::chrono::steady_clock::now() - from; };
			{
				telemetry::Recorder out(settingsFor("spawn"));
				out.holdWriter = &disk;
				out.closeLimit = std::chrono::milliseconds(100);
				CHECK(out.open(file.path.string(), {}, 0));
				for (int i = 0; i < (full ? 1000000 : 10) && !out.failed(); ++i) {
					out.event(Category::Spawn, "x", 1, {}).integer("i", i);
				}
				CHECK(out.failed() == full);
				if (finished) {
					CHECK(!out.finish(3, "closed") && out.failed());
				}
			}
			CHECK(elapsed() < std::chrono::seconds(5));
			CHECK(telemetry::Recorder::writerLeftBehind());
			telemetry::Recorder another(settingsFor("spawn"));
			CHECK(!another.open(next.path.string(), {}, 0) && !std::filesystem::exists(next.path)); // no second one beside it
			stands.unlock();
			for (int i = 0; i < 5000 && telemetry::Recorder::writerLeftBehind(); ++i) {
				std::this_thread::sleep_for(std::chrono::milliseconds(1));
			}
			CHECK(!telemetry::Recorder::writerLeftBehind()); // it ended and touches `disk` no more
			CHECK(file.lines().empty());
			telemetry::Recorder after(settingsFor("spawn"));
			CHECK(after.open(next.path.string(), {}, 0) && after.finish(1, "time"));
		}
	}
}

// No file: a round in a window is played without one, a headless one isn't played.
TEST(Telemetry_ARoundWhoseFileCannotBeMade)
{
	const telemetry::Settings settings = settingsFor("spawn");
	TelemetryFile file, next;
	std::optional<telemetry::Recorder> out;
	CHECK(telemetry::openForRound(out, settings, true, file.path.string(), {}, 0) && out && !out->waits);
	CHECK(out->finish(1, "closed"));
	const size_t lines = file.lines().size();
	for (const std::string& path : {file.path.string(), (file.path / "nowhere" / "x.jsonl").string()}) { // there already; no such directory
		CHECK(telemetry::openForRound(out, settings, true, path, {}, 0) && !out);
		CHECK(!telemetry::openForRound(out, settings, false, path, {}, 0) && !out);
	}
	CHECK(file.lines().size() == lines); // left alone

	// The next map after a disk that hung, and the one after the disk came back.
	std::mutex disk;
	std::unique_lock<std::mutex> stands(disk);
	{
		TelemetryFile hung;
		telemetry::Recorder before(settings);
		before.holdWriter = &disk;
		before.closeLimit = std::chrono::milliseconds(50);
		CHECK(before.open(hung.path.string(), {}, 0) && !before.finish(1, "next_map"));
	}
	CHECK(telemetry::openForRound(out, settings, true, next.path.string(), {}, 0) && !out);
	stands.unlock();
	for (int i = 0; i < 5000 && telemetry::Recorder::writerLeftBehind(); ++i) {
		std::this_thread::sleep_for(std::chrono::milliseconds(1));
	}
	CHECK(telemetry::openForRound(out, settings, false, next.path.string(), {}, 0) && out && out->waits);
	CHECK(out->finish(1, "time"));
}

// A headless round waits instead, and what still queues at the end is written before finish() returns.
TEST(Telemetry_AHeadlessRoundWaitsForTheDisk)
{
	TelemetryFile file;
	std::mutex disk;
	telemetry::Recorder out(settingsFor("spawn"));
	out.holdWriter = &disk;
	out.waits = true;
	CHECK(out.open(file.path.string(), {}, 0));
	std::unique_lock<std::mutex> stands(disk);
	std::thread game([&] {
		for (int i = 0; i < 150000; ++i) { // more than the queue holds
			out.event(Category::Spawn, "x", 1, {}).integer("i", i);
		}
	});
	std::this_thread::sleep_for(std::chrono::milliseconds(20));
	stands.unlock();
	game.join();
	CHECK(out.finish(2, "time"));
	const std::vector<std::string> lines = file.lines();
	CHECK(lines.size() == 150002);
	CHECK(lines.back().find("\"e\":\"end\",\"reason\":\"time\",\"lines\":150001}") != std::string::npos);
}
