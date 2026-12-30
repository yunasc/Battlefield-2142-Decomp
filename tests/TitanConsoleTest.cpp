// A boarder's rounds at a Titan's console from where it really stands (enhanced.botTitan; retail has no bots in
// gpm_ti). BotsTitan.cpp takes a spot from its cell's middle, and the soldier shoots from anywhere in the cell: in
// Suez_Canal's round of bot seed 505 one emptied its magazine into the corridor's wall 0.4 m ahead of it, while the
// cell's middle, 0.34 m away, sees the console. The rounds, their contacts and the damage are the world's own.
#include "Game/Bots.h"
#include "TitanLevel.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <optional>
#include <string>

using namespace dice::hfe;
using titantest::TitanLevel;

namespace {

constexpr const char* kRifle = "unl_lar_rifle";
constexpr uint32_t kWall = 4103, kConsole = 4110;    // the corridor's and the consoles' materials
const physics::Vec3 kMiddle {-13.0f, -5.9461f, -41.5f}; // the cell's, in the EU Titan's frame
const physics::Vec3 kNear {-13.0305f, -5.9462f, -41.4063f}; // as near it as the wall lets a soldier stand (0.1 m)
const physics::Vec3 kEdge {-12.6925f, -5.9462f, -41.3613f}; // where the soldier stood
constexpr float kAzimuth = 127.60f; // its look in that frame (37.60 in the world, the Titan's +z along the world's -x)
constexpr float kDegrees = 57.29578f;

struct Outcome {
	bool ready = false;     // the scene is the recorded one
	int shots = 0;
	int atSpot = 0;         // standing in TitanAttack: the bot fires so only where its part's field is 0
	int blocked = 0;        // fired with the way from the camera to the part aimed at closed
	int wall = 0;           // stopped by the wall, the console unhurt
	int hits = 0;           // on console 01, hurting it
	bool firstHit = false;  // the first shot did
	float firstLost = 0;
};

float length(const physics::Vec3& v) { return std::sqrt(physics::lengthSquared(v)); }

// One PAC bot with a full rifle at `spot`, looking along `azimuth` (the Titan's frame), until it hurts console 01 or for 10 s.
Outcome shootConsole(const char* gameDir, const char* label, const physics::Vec3& spot, float azimuth)
{
	Outcome out;
	TitanLevel level(gameDir, "Suez_Canal", 48, true, "mods/Project_Remaster_v17_Final");
	CHECK(level.loaded);
	if (!level.loaded) return out;
	game::GameWorld& world = *level.world;
	const auto* found = level.titan(2);
	CHECK(found != nullptr);
	if (!found) return out;
	const uint32_t titan = found->object;
	world.setHitPoints(titan, found->maxHitPoints * 0.605f); // the outer shield down (61 %), the Titan not yet stopped (60 %)
	level.run(1);
	CHECK(level.titan(2) && !level.titan(2)->shield);
	uint32_t console = 0;
	int whole = 0;
	for (const auto& p : world.titanParts(2, titan)) {
		if (p.kind != game::GameWorld::TitanPartInfo::Console) continue;
		whole += !p.wreck && p.hitPoints == p.maxHitPoints;
		if (p.name == "eu_titan_console_01") console = p.id;
	}
	CHECK(whole == 4 && console != 0);
	if (!console) return out;

	world::ObjectTemplate* kit = level.templates.create("Kit", "test_kit_console");
	kit->children().push_back({kRifle, {}, {}});
	const int id = world.addPlayer("Boarder", 1, true);
	world.setKit(id, "test_kit_console", "pac_light_soldier");
	CHECK(world.spawnSoldier(id));
	game::GameWorld::PlayerInfo info;
	CHECK(world.playerInfo(id, info));
	CHECK(world.setSoldierPosition(info.soldier, world.titanToWorld(titan, spot)));
	level.run(2); // the rifle's deployment (delayToUse 1.35); no bot runs yet
	const physics::Vec3 ahead = world.titanToWorld(titan, {std::sin(azimuth / kDegrees), 0, std::cos(azimuth / kDegrees)})
		- world.titanToWorld(titan, {});
	const float yaw = std::atan2(ahead.x, ahead.z) * kDegrees;
	// Turned there in steps: past 40 degrees of the head's twist one large turn is not taken exactly.
	for (int i = 0; i < 40 && world.playerInfo(id, info); ++i) {
		game::SoldierInput look;
		look.turn = std::clamp(std::remainder(yaw - info.yaw, 360.0f), -20.0f, 20.0f);
		world.setInput(id, look);
		level.run(1 / 30.0f);
	}
	world.setInput(id, {});

	const auto rounds = [&] {
		for (const auto& w : world.weaponAmmo(id)) {
			if (w.weapon == kRifle) return w.inMag;
		}
		return -1;
	};
	const auto eyeOf = [](const game::GameWorld::PlayerInfo& p) { return p.position + physics::Vec3 {0, 1 + p.eyeAboveBody, 0}; };
	// The first thing a round from there (the Titan's frame) meets on its way to the middle of a part, as makeField asks.
	const auto meets = [&](const physics::Vec3& eye, uint32_t part) -> uint32_t {
		physics::Vec3 aim;
		if (!world.titanPartAimPoint(part, aim)) return 0;
		return world.titanLocalShot(titan, eye, aim + (aim - eye) * (0.5f / length(aim - eye)));
	};
	CHECK(world.playerInfo(id, info) && info.alive);
	const physics::Vec3 stood = world.titanToLocal(titan, info.position);
	const bool middleSees = meets(kMiddle + physics::Vec3 {0, 1.5f, 0}, console) == console;
	const bool cameraSees = meets(world.titanToLocal(titan, eyeOf(info)), console) == console;
	const int full = rounds();
	std::fprintf(stderr, "  %s: at %.4f %.4f %.4f, %.3f m from its place, yaw %.2f, %d rounds; console 01 seen from the cell's middle %d, from the camera %d\n",
		label, stood.x, stood.y, stood.z, length(stood - spot), std::remainder(info.yaw, 360.0f), full, middleSees, cameraSees);
	CHECK(length(stood - spot) < 0.05f);
	CHECK(std::fabs(std::remainder(info.yaw - yaw, 360.0f)) < 0.1f);
	CHECK(full == 40);
	CHECK(middleSees);
	out.ready = length(stood - spot) < 0.05f && full == 40 && middleSees;

	const char* old = std::getenv("BF2142_BOT_SEED");
	const std::optional<std::string> seed = old ? std::optional<std::string>(old) : std::nullopt;
	test::setEnv("BF2142_BOT_SEED", "505"); // read as the settings are made; the world's seed is the default, 1973272912
	game::BotSettings settings;
	seed ? test::setEnv("BF2142_BOT_SEED", seed->c_str()) : test::unsetEnv("BF2142_BOT_SEED");
	game::registerBotConsoleMethods(level.console, settings);
	std::string text;
	CHECK(level.console.run("AI/AIBehaviours.ai", {}, text));
	CHECK(level.console.run("AI/AIDefault.ai", {}, text));
	for (const std::string& script : world::templateScripts(level.files, "Objects/", true)) {
		if (script.size() > 3 && script.compare(script.size() - 3, 3, ".ai") == 0) level.console.run(script, {}, text);
	}
	const bool enhanced = true;
	settings.enhanced = &enhanced;
	settings.botTitan = &enhanced;
	settings.botMovement = &enhanced;
	settings.skill = 0.85f;
	game::BotManager bots(world, settings);

	int left = full, tick = 0;
	float health = world.hitPoints(console);
	size_t impacts = world.impactsTotal();
	physics::Vec3 eye = eyeOf(info); // at the last tick's end: where this tick's round leaves from
	bool alive = true;
	level.afterTick = [&] {
		++tick;
		alive = alive && world.playerInfo(id, info) && info.alive;
		if (!alive) return;
		const int now = rounds();
		const float after = world.hitPoints(console);
		const size_t fresh = std::min(world.impactsTotal() - impacts, world.impacts().size());
		if (now < left) {
			const game::SoldierInput input = bots.lastInputFor(id);
			// What it aims at: the whole console or core nearest its look.
			const float y = info.yaw / kDegrees, p = input.aimPitch / kDegrees;
			const physics::Vec3 along {std::sin(y) * std::cos(p), std::sin(p), std::cos(y) * std::cos(p)};
			std::string name = "none";
			uint32_t target = 0;
			float best = -2;
			for (const auto& part : world.titanParts(2, titan)) {
				physics::Vec3 aim;
				if ((part.kind != game::GameWorld::TitanPartInfo::Console && part.kind != game::GameWorld::TitanPartInfo::Core)
					|| part.wreck || !world.titanPartAimPoint(part.id, aim)) {
					continue;
				}
				const physics::Vec3 d = world.titanToWorld(titan, aim) - eye;
				if (const float cosine = physics::dot(d, along) / length(d); cosine > best) {
					best = cosine;
					target = part.id;
					name = part.name;
				}
			}
			const bool clear = meets(world.titanToLocal(titan, eye), target) == target;
			// Its first contact: a round flies 26.7 m a tick, so one fired aboard lands in the tick it leaves (tick: stepPlayersBefore, then stepProjectiles).
			const game::GameWorld::Impact* contact = nullptr;
			for (size_t i = world.impacts().size() - fresh; i < world.impacts().size() && !contact; ++i) {
				if (length(world.impacts()[i].point - eye) < 27) contact = &world.impacts()[i];
			}
			CHECK(contact != nullptr);
			const float lost = health - after;
			const bool hit = contact && contact->object == console && contact->material == kConsole && lost > 0;
			++out.shots;
			out.atSpot += bots.behaviour(id) == "TitanAttack" && input.throttle == 0;
			out.blocked += !clear;
			out.wall += contact && contact->object == titan && contact->material == kWall && lost == 0;
			out.hits += hit;
			if (out.shots == 1) {
				out.firstHit = hit;
				out.firstLost = lost;
			}
			const physics::Vec3 feet = world.titanToLocal(titan, info.position), camera = world.titanToLocal(titan, eye);
			const physics::Vec3 way = contact ? contact->point - eye : physics::Vec3 {};
			std::fprintf(stderr, "    tick %d %s, throttle %.1f strafe %.1f: at %s (%u), way clear %d; feet %.4f %.4f %.4f, %.3f m from the cell's middle; camera %.4f %.4f %.4f, look %.2f %.2f, round %.2f %.2f; met %s, material %u, at %.2f m; console 01 -%.2f, %.1f left; %d rounds\n",
				tick, bots.behaviour(id).c_str(), input.throttle, input.strafe, name.c_str(), target, clear, feet.x, feet.y, feet.z,
				length(feet - kMiddle), camera.x, camera.y, camera.z, std::remainder(info.yaw, 360.0f), input.aimPitch,
				std::atan2(way.x, way.z) * kDegrees, std::atan2(way.y, std::hypot(way.x, way.z)) * kDegrees,
				!contact ? "nothing" : contact->object == console ? "console 01" : contact->object == titan ? "the hull" : "another object",
				contact ? contact->material : 0, length(way), lost, after, now);
		}
		left = now;
		health = after;
		impacts = world.impactsTotal();
		eye = eyeOf(info);
		bots.update(1 / 30.0f);
	};
	bots.update(1 / 30.0f);
	const float ran = level.runUntil(10, [&] { return out.hits > 0 || !alive; }, 1 / 30.0f);
	level.afterTick = nullptr; // (the bots go first)
	std::fprintf(stderr, "  %s: %.1f s, %d shots, %d from a spot of its field, %d with the way closed, %d stopped by the wall, %d on console 01\n",
		label, ran, out.shots, out.atSpot, out.blocked, out.wall, out.hits);
	CHECK(alive);
	return out;
}

} // namespace

// A: from the cell's edge, the wall in the way: no round into it, and the console hurt within 10 s all the same.
TEST(Titan_ConsoleShotFromTheCellsEdge)
{
	REMASTER_ONLY();
	const char* gameDir = std::getenv("BF2142_GAME_DIR");
	if (!gameDir) return;
	const Outcome a = shootConsole(gameDir, "A", kEdge, kAzimuth);
	CHECK(a.ready);
	CHECK(a.blocked == 0);
	CHECK(a.wall == 0);
	CHECK(a.hits > 0);
}

// B: from the cell's middle, a quarter turn away at first: the same rifle's first round hurts the console.
TEST(Titan_ConsoleShotFromTheCellsMiddle)
{
	REMASTER_ONLY();
	const char* gameDir = std::getenv("BF2142_GAME_DIR");
	if (!gameDir) return;
	const Outcome b = shootConsole(gameDir, "B", kNear, kAzimuth + 90);
	CHECK(b.ready);
	CHECK(b.blocked == 0 && b.wall == 0);
	CHECK(b.firstHit);
	CHECK(std::fabs(b.firstLost - 37.5f) < 0.1f); // 25 within 40 m, x 1.5 of material 27 on 4110
}

// C: where the way has just opened past the wall's edge: the rounds' spread is given room too.
TEST(Titan_ConsoleShotPastTheWallsEdge)
{
	REMASTER_ONLY();
	const char* gameDir = std::getenv("BF2142_GAME_DIR");
	if (!gameDir) return;
	const Outcome c = shootConsole(gameDir, "C", kMiddle + physics::Vec3 {0, 0, 0.12f}, kAzimuth + 90);
	CHECK(c.ready);
	CHECK(c.blocked == 0);
	CHECK(c.wall == 0);
	CHECK(c.hits > 0);
}
