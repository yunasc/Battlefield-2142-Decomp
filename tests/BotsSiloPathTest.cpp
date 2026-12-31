#include "AI/NavMesh.h"
#include "Game/Bots.h"
#include "Game/GameLogic.h"
#include "Game/ScriptBridge.h"
#include "Python/ScriptHost.h"
#include "TitanLevel.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iterator>
#include <optional>
#include <string>
#include <vector>

using namespace dice::hfe;
using titantest::TitanLevel;

namespace {

constexpr const char* kRemaster = "mods/Project_Remaster_v17_Final";

struct Spot {
	float x, z;
};

// A Remaster level's gpm_ti 48 with its mesh, which runs on under the silos the mode puts there, and one
// soldier on foot sent about with ai.botMoveTo.
struct SiloField {
	TitanLevel level;
	game::BotSettings settings;
	bool enhanced, titan;
	std::optional<ai::NavMesh> mesh;
	std::optional<game::BotManager> bots;
	int id = -1;
	uint64_t trace = 14695981039346656037ull; // every tick's position, to compare two builds by
	SiloField(const char* gameDir, bool titanPlay, bool start = true, const std::string& map = "Suez_Canal", bool enhancedOn = true)
		: level(gameDir, map, 48, start, kRemaster, true), enhanced(enhancedOn), titan(titanPlay)
	{
		CHECK(level.loaded);
		if (!level.loaded) return;
		game::registerBotConsoleMethods(level.console, settings);
		std::string out;
		CHECK(level.console.run("AI/AIBehaviours.ai", {}, out));
		CHECK(level.console.run("AI/AIDefault.ai", {}, out));
		for (const std::string& script : world::templateScripts(level.files, "Objects/", true)) {
			if (script.size() > 3 && script.compare(script.size() - 3, 3, ".ai") == 0) {
				level.console.run(script, {}, out);
			}
		}
		const std::string path = "Levels/" + map + "/";
		level.console.run(path + "ai/AI.ai", {}, out);
		level.console.run("AI/AIDefaultStrategies.ai", {}, out);
		level.console.run("AI/AIDefaultStrategiesAdd.ai", {}, out);
		settings.viewDistance = 300;
		settings.enhanced = &enhanced;
		settings.botTitan = &titan;
		bots.emplace(*level.world, settings);
		std::vector<uint8_t> qtr, clb;
		CHECK(level.files.readFile(path + "AIPathFinding/Infantry.qtr", qtr) && level.files.readFile(path + "AIPathFinding/Infantry.clb", clb));
		mesh = ai::parseNavMesh(qtr, clb);
		CHECK(mesh.has_value());
		bots->setNavMesh(mesh ? &*mesh : nullptr);
		bots->attach(settings);
		level.afterTick = [this] { bots->update(1 / 30.0f); };
	}
	bool addBot()
	{
		id = bots->addBot("", 1);
		const bool there = id >= 0 && level.world->spawnSoldier(id);
		CHECK(there);
		return there;
	}
	game::GameWorld::PlayerInfo info() const
	{
		game::GameWorld::PlayerInfo i;
		CHECK(level.world->playerInfo(id, i));
		return i;
	}
	physics::Vec3 ground(Spot s) const { return {s.x, level.world->terrainHeight(s.x, s.z), s.z}; }
	void place(Spot s)
	{
		const physics::Vec3 at = ground(s);
		CHECK(mesh->findPolygon({at.x, at.y, at.z}) >= 0);
		CHECK(level.world->setSoldierPosition(info().soldier, at));
	}
	void order(const physics::Vec3& to)
	{
		char line[96];
		std::snprintf(line, sizeof line, "ai.botMoveTo 1 %.2f/%.2f/%.2f %d", to.x, to.y, to.z, id);
		std::string out;
		level.console.execute(line, out);
	}
	// Sends him from one spot to another: the seconds until he is within `near` metres of it, -1 if not in `limit`.
	float walk(Spot from, Spot to, float near = 2, float limit = 20)
	{
		place(from);
		order(ground(to));
		for (int tick = 0; tick < static_cast<int>(limit * 30); ++tick) {
			level.run(1 / 30.0f);
			const physics::Vec3 p = info().position;
			for (const float v : {p.x, p.y, p.z}) {
				uint32_t bits;
				std::memcpy(&bits, &v, 4);
				trace = (trace ^ bits) * 1099511628211ull;
			}
			if (std::hypot(p.x - to.x, p.z - to.z) <= near) return static_cast<float>(tick + 1) / 30;
		}
		return -1;
	}
	// A new soldier, nothing left of the last way (a vehicle taken, a death on it).
	bool respawn()
	{
		if (info().alive) level.world->suicide(info().soldier);
		level.run(1 / 30.0f);
		return !info().alive && level.world->spawnSoldier(id);
	}
	// Takes away what he could leave an order for: every vehicle but the silos and Titans.
	void clearVehicles()
	{
		for (const auto& v : level.world->vehicleList()) {
			bool keep = level.world->isTitan(v.object);
			for (const auto& silo : level.world->missileSilos()) keep = keep || v.object == silo.object;
			if (!keep) level.objects.remove(v.object);
		}
	}
	bool siloAt(Spot s) const
	{
		for (const auto& v : level.world->vehicleList()) {
			for (const auto& silo : level.world->missileSilos()) {
				if (v.object == silo.object && std::hypot(v.position.x - s.x, v.position.z - s.z) < 0.5f) return true;
			}
		}
		return false;
	}
};

struct Line {
	const char* name;
	Spot silo, a, b; // a and b on either side of the silo; mesh and statics between them are clear but for it
};

const Line kLines[] = {
	{"Dry Lake", {263.6f, -181.1f}, {275.7f, -174.1f}, {251.4f, -188.1f}},
	{"Dry Lake 2", {263.6f, -181.1f}, {251.4f, -174.1f}, {275.7f, -188.1f}},
	{"Outer Bridge Lock", {-115.4f, 16.1f}, {-101.4f, 16.1f}, {-129.4f, 16.1f}},
	{"Outer Bridge Lock 2", {-115.4f, 16.1f}, {-115.4f, 30.1f}, {-115.4f, 2.1f}},
	{"Oil Station", {358.4f, 50.0f}, {365.4f, 62.2f}, {351.4f, 37.9f}},
	{"Oil Station 2", {358.4f, 50.0f}, {350.6f, 57.8f}, {366.2f, 42.3f}},
	{"Oil Depot", {68.4f, 206.9f}, {76.1f, 214.7f}, {60.6f, 199.1f}},
	{"Oil Depot 2", {68.4f, 206.9f}, {71.2f, 217.5f}, {65.5f, 196.3f}},
	{"Trash Dump", {69.7f, -57.4f}, {83.7f, -57.4f}, {55.7f, -57.4f}},
	{"Trash Dump 2", {69.7f, -57.4f}, {76.7f, -45.3f}, {62.7f, -69.6f}},
};

} // namespace

// The outline of what isn't a proper solid from above: points in a line (a wall, whatever its height), on one spot
// or so nearly in a line that the widened corners would lie far off (their edges once met at infinity) make none.
// Anything else has finite corners round all of it.
TEST(Bots_SiloOutlineOfDegeneratePoints)
{
	using Points = std::vector<physics::Vec3>;
	game::SiloOutline out;
	const Points none[] = {{}, {{1, 2, 3}}, {{1, 2, 3}, {1, 2, 3}, {1, 2, 3}}, {{1, 0, 3}, {1, 5, 3}, {1, 9, 3}}, {{0, 0, 0}, {4, 0, 0}}, {{0, 0, 0}, {4, 0, 0}, {4, 3, 0}, {0, 3, 0}},
		{{500, 0, -300}, {502, 1, -298}, {504, 2, -296}, {506, 0, -294}}, {{0, 0, 0}, {10, 0, 0}, {5, 0, 0.001f}}, {{600.1f, 0, 88.7f}, {610.3f, 0, 91.9f}, {605.2f, 3, 90.3f}}};
	for (const Points& points : none) {
		CHECK(!game::siloOutline(points, out));
	}
	const auto whole = [&out](const Points& points) {
		const std::vector<physics::Vec3>* rings[] = {&out.body, &out.corners, &out.near};
		const float by[] = {0.35f, 0.7f, 4};
		for (int r = 0; r < 3; ++r) {
			const std::vector<physics::Vec3>& ring = *rings[r];
			CHECK(ring.size() >= 3 && ring.size() == out.solid.size());
			for (size_t i = 0; i < ring.size(); ++i) {
				CHECK(std::isfinite(ring[i].x) && std::isfinite(ring[i].z) && std::hypot(ring[i].x - out.solid[i].x, ring[i].z - out.solid[i].z) < 4.5f * by[r]);
				const physics::Vec3 &a = ring[i], &b = ring[(i + 1) % ring.size()];
				const float length = std::hypot(b.x - a.x, b.z - a.z);
				for (const physics::Vec3& p : points) { // each lies `by` within every edge
					CHECK(((b.x - a.x) * (p.z - a.z) - (b.z - a.z) * (p.x - a.x)) / length > by[r] - 0.01f);
				}
			}
		}
	};
	const Points box = {{-4, 0, -3}, {4, 0, -3}, {4, 0, 3}, {-4, 0, 3}, {-4, 5, -3}, {4, 5, 3}, {0, 2, -3}, {0, 9, 0}};
	CHECK(game::siloOutline(box, out) && out.solid.size() == 4 && out.low == 0 && out.high == 9);
	whole(box);
	float widest = 0;
	for (const physics::Vec3& c : out.corners) widest = std::max(widest, c.x);
	CHECK(std::fabs(widest - 4.7f) < 0.001f);
	const Points thin = {{0, 0, 0}, {5, 0, 0}, {5, 0, 0.01f}, {0, 0, 0.01f}}; // thin, its corners square: a proper one
	CHECK(game::siloOutline(thin, out));
	whole(thin);
	// Turned any way and far from the origin, the collision's repeated corners come out a rounding apart.
	for (int turn = 0; turn < 720; ++turn) {
		const float a = turn * 0.00873f, c = std::cos(a), z = std::sin(a);
		Points points;
		for (int copy = 0; copy < 3; ++copy) {
			for (const physics::Vec3& p : box) {
				const float e = copy * 0.00004f;
				points.push_back({-621.6f + c * p.x + z * p.z + e, p.y, 488.4f - z * p.x + c * p.z - e * static_cast<float>(turn % 3)});
			}
		}
		const bool made = game::siloOutline(points, out);
		CHECK(made);
		if (made) whole(points);
	}
}

// The mode's missile silos aren't in the infantry mesh, and the follower's sidestep leaves them out as
// retail's does (0x100e6656: neither a Mobile part nor ITObstacle), so a soldier whose way crosses one
// walked into its side, failed after 10 s and planned the same way again. enhanced.botTitan: he goes
// round its outline. Every silo both ways, and what stands beside one is still reached. Each way in a level of its own.
TEST(Bots_WalkRoundATitanSilo)
{
	REMASTER_ONLY();
	const char* gameDir = std::getenv("BF2142_GAME_DIR");
	if (!gameDir) return;
	const auto walk = [gameDir](const char* name, Spot from, Spot to, float near = 2) {
		SiloField field(gameDir, true);
		if (!field.level.loaded || !field.mesh || !field.addBot()) return;
		CHECK(field.bots->siloOutlines().empty()); // (made as they are first updated)
		const float t = field.walk(from, to, near);
		std::fprintf(stderr, "  %s: %.1f s\n", name, t);
		CHECK(t >= 0 && field.bots->siloOutlines().size() == field.level.world->missileSilos().size());
	};
	for (const Line& l : kLines) {
		walk(l.name, l.a, l.b);
		walk("  back", l.b, l.a);
	}
	// A spot against the silo's far side, and the recorded one (seed 601, a tank 8 m behind it).
	walk("behind it", {275.8f, -170.8f}, {260.1f, -184.0f}, 1.5f);
	walk("the recorded way", {270.7f, -176.8f}, {255.2f, -182.3f});
}

// Without enhanced, or without enhanced.botTitan, retail's rule: no silo is outlined at any tick (roundSilo then
// gives back the follower's point), some ways end at its side, and the two walk the same to the bit. To hold a build
// to another's walks, give the hash the other prints as BF2142_SILO_TRACE.
TEST(Bots_SiloPathOffIsRetail)
{
	REMASTER_ONLY();
	const char* gameDir = std::getenv("BF2142_GAME_DIR");
	if (!gameDir) return;
	int held = 0;
	uint64_t all = 14695981039346656037ull;
	for (const Line& l : kLines) {
		uint64_t trace[2] = {};
		for (const bool enhanced : {false, true}) {
			SiloField field(gameDir, !enhanced, true, "Suez_Canal", enhanced);
			if (!field.level.loaded || !field.mesh || !field.addBot()) return;
			bool outlined = false;
			field.level.afterTick = [&] {
				field.bots->update(1 / 30.0f);
				outlined = outlined || !field.bots->siloOutlines().empty();
			};
			held += field.walk(l.a, l.b) < 0;
			CHECK(!outlined);
			trace[enhanced] = field.trace;
		}
		CHECK(trace[0] == trace[1]);
		all = (all ^ trace[0]) * 1099511628211ull;
	}
	std::fprintf(stderr, "  %d of %zu ways not made, trace %016llx\n", held, 2 * std::size(kLines), static_cast<unsigned long long>(all));
	CHECK(held > 0);
	if (const char* other = std::getenv("BF2142_SILO_TRACE")) {
		CHECK(std::strtoull(other, nullptr, 16) == all);
	}
}

// With it, a way that passes 18 m off the silo is the one walked without it, to the bit.
TEST(Bots_SiloPathClearOfASilo)
{
	REMASTER_ONLY();
	const char* gameDir = std::getenv("BF2142_GAME_DIR");
	if (!gameDir) return;
	uint64_t trace[2] = {};
	for (const bool titan : {false, true}) {
		SiloField field(gameDir, titan);
		if (!field.level.loaded || !field.mesh || !field.addBot()) return;
		CHECK(field.walk({282.4f, -166.2f}, {250.9f, -160.6f}) >= 0);
		trace[titan] = field.trace;
	}
	CHECK(trace[0] == trace[1]);
}

// The shipped gpm_ti.py: sent to the silo's point, or to a spot on its far side, he takes it, standing within
// 6 m of the point (the vanilla silos' sphere; Remaster's Dry Lake has 20 m, so its capture alone tells little).
TEST(ScriptHost_BotTakesASiloRoundItsOutline)
{
	REMASTER_ONLY();
	const char* gameDir = std::getenv("BF2142_GAME_DIR");
	if (!gameDir) return;
	for (const bool toTheFarSide : {false, true}) {
		SiloField field(gameDir, true, false);
		if (!field.level.loaded || !field.mesh) return;
		game::GameWorld& world = *field.level.world;
		game::GameLogic logic;
		logic.mapSize = 48;
		game::ServerSettings server;
		server.gameMode = "gpm_ti";
		server.mapName = "Suez_Canal";
		game::ScriptBridge bridge(world, logic, server, kRemaster);
		std::string errors;
		script::ScriptHost host(bridge, {std::string(gameDir) + "/python", std::string(gameDir) + "/" + kRemaster + "/python",
				std::string(gameDir) + "/mods/bf2142/python"},
			[&errors](const std::string& line) {
				if (line.compare(0, 7, "stderr:") == 0) errors += line + "\n";
			});
		field.level.sink = [&host](const std::string& event, const game::ScriptArgs& args) { host.raise(event, args); };
		logic.setEventSink(field.level.sink);
		field.level.afterTick = [&] {
			logic.tick(1.0f / 30);
			host.update();
			field.bots->update(1 / 30.0f);
		};
		world.startRound();
		logic.startRound();
		CHECK(host.startGameMode("gpm_ti"));
		host.setGameStatus(game::GameStatus::PreGame);
		host.setGameStatus(game::GameStatus::Playing);
		field.level.run(0.5f);
		CHECK(field.siloAt({263.6f, -181.1f}));
		if (!field.addBot()) return;
		int point = -1;
		for (const auto& silo : world.missileSilos()) {
			if (std::hypot(silo.position.x - 263.6f, silo.position.z + 181.1f) < 0.5f) point = silo.controlPoint;
		}
		const auto held = [&] {
			for (const auto& p : world.controlPointList()) {
				if (p.id == point) return p;
			}
			return game::GameWorld::ControlPointInfo {};
		};
		CHECK(point >= 0 && held().team != 1);
		field.place({275.8f, -170.8f});
		field.order(toTheFarSide ? field.ground({260.1f, -184.0f}) : held().position);
		float took = -1, near = 0; // near: seconds within 6 m by then
		for (int t = 0; t < 60 && took < 0; ++t) {
			field.level.run(1);
			near += std::sqrt(physics::lengthSquared(field.info().position - held().position)) <= 6;
			took = held().team == 1 ? static_cast<float>(t + 1) : -1;
		}
		const physics::Vec3 at = field.info().position;
		std::fprintf(stderr, "  %s: taken after %.0f s, %.0f of them by it, at %.1f %.1f\n", toTheFarSide ? "far side" : "the point", took, near, at.x, at.z);
		if (!errors.empty()) std::fprintf(stderr, "%s", errors.c_str());
		CHECK(took >= 0 && near >= 15 && errors.empty());
	}
}

// Every silo of the Remaster's Titan maps, 24 m across it in 16 directions, a new soldier each time, where the
// ground and the mesh run level all the way (354 ways). About 20 s, so only with BF2142_SILO_SWEEP=1 (or a map's
// name). Battle_for_Frankfurt isn't in it: it ships no AI files at all, so it has no bots.
TEST(Bots_WalkRoundEverySiloOptIn)
{
	REMASTER_ONLY();
	const char* gameDir = std::getenv("BF2142_GAME_DIR");
	const char* sweep = std::getenv("BF2142_SILO_SWEEP");
	if (!gameDir || !sweep) return;
	// The ways that must be made of those that qualify. The two missing start inside a static
	// (Gibraltar's harbour edge by silo 202, Minsk's ruined house by silo 506).
	const struct {
		const char* name;
		int made, all;
	} maps[] = {{"Backstab", 10, 10}, {"Belgrade", 20, 20}, {"Bridge_at_Remagen", 22, 22}, {"Camp_Gibraltar", 5, 6}, {"Cerbere_Landing", 4, 4},
		{"Fall_of_Berlin", 18, 18}, {"Highway_Tampa", 34, 34}, {"Minsk", 27, 28}, {"Molokai", 14, 14}, {"Operation_Imra", 32, 32},
		{"Port_Bavaria_Day", 20, 20}, {"Port_Bavaria_Night", 20, 20}, {"Shuhia_Taiba", 44, 44}, {"Sidi_Power_Plant", 20, 20},
		{"Suez_Canal", 24, 24}, {"Verdun", 38, 38}};
	int ran = 0;
	for (const auto& map : maps) {
		if (std::strcmp(sweep, "1") != 0 && std::strcmp(sweep, map.name) != 0) continue;
		++ran;
		SiloField field(gameDir, true, true, map.name);
		if (!field.level.loaded || !field.mesh || !field.addBot()) {
			CHECK(!"the level and its bot are there");
			continue;
		}
		field.level.afterTick = [&field, tick = 0]() mutable {
			if (tick++ % 15 == 0) field.clearVehicles(); // (the spawners bring more)
			field.bots->update(1 / 30.0f);
		};
		int made = 0, all = 0;
		float time = 0;
		for (const auto& silo : field.level.world->missileSilos()) {
			for (int k = 0; k < 16; ++k) {
				const float a = k * 0.392699f + 0.1f, dx = 12 * std::cos(a), dz = 12 * std::sin(a);
				const Spot from {silo.position.x + dx, silo.position.z + dz}, to {silo.position.x - dx, silo.position.z - dz};
				bool level = true;
				for (int q = 0; q <= 48 && level; ++q) {
					const auto p = field.ground({from.x - dx * q / 24, from.z - dz * q / 24});
					level = std::fabs(p.y - silo.position.y) < 1.5f && field.mesh->findPolygon({p.x, p.y, p.z}, 1.0f) >= 0;
				}
				if (!level) continue;
				++all;
				CHECK(field.respawn());
				const uint32_t soldier = field.info().soldier;
				const float t = field.walk(from, to, 3, 25); // (by something parked an order ends up to 2.5 m short)
				made += t >= 0;
				time += t >= 0 ? t : 25;
				const auto end = field.info();
				if (t < 0) {
					std::fprintf(stderr, "    %s silo %d way %d: %.1f %.1f -> %.1f %.1f ended at %.1f %.1f%s%s\n", map.name, silo.controlPoint, k, from.x, from.z,
						to.x, to.z, end.position.x, end.position.z, end.soldier != soldier ? ", he died" : "", end.vehicle ? ", in a vehicle" : "");
				}
			}
		}
		std::fprintf(stderr, "  %s: %d of %d, %.1f s\n", map.name, made, all, time);
		CHECK(made >= map.made && all == map.all);
	}
	CHECK(ran > 0); // a name that isn't one
}
