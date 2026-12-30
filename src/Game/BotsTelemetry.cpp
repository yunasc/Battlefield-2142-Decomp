// The bots' telemetry (Telemetry.h): what their routes, their stuck flags and
// their targets became in this update. It reads the bots, never writes them.
#include "Bots.h"

#include "World/Object.h"
#include "World/ObjectTemplateManager.h"

#include <cmath>

namespace dice::hfe::game {

using telemetry::Category;
using Freed = ai::PathFollower::Freed;

namespace {

const char* nameOf(Freed by)
{
	switch (by) {
	case Freed::None: return "";
	case Freed::Moved: return "moved";
	case Freed::NoInput: return "no_input";
	case Freed::NewGoal: return "move_over";
	case Freed::Replanned: return "replanned";
	case Freed::NoPath: return "no_path";
	case Freed::Lost: return "lost";
	case Freed::Reset: return "reset";
	}
	return "";
}

const char* lockName(int state) { return state == 2 ? "locked" : state == 1 ? "tracking" : "none"; }

} // namespace

void BotManager::recordBots()
{
	telemetry::Recorder& out = *m_world.recorder();
	const bool navigation = out.on(Category::AiNavigation), combat = out.on(Category::AiCombat);
	const bool antiAir = out.on(Category::AiAntiAir), bailOut = out.on(Category::AiBailOut);
	if (!navigation && !combat && !antiAir && !bailOut) {
		return;
	}
	if (antiAir) {
		recordAircraft();
	}
	const uint32_t tick = m_world.ticks();
	const bool sample = navigation && out.sampleDue(tick);
	// A bot's death, its going or its number given to another ends what was under way.
	// `released`: it plays on, but no longer as a bot of ours (deactivate).
	const auto end = [&](int id, RecordedBot& was, const char* why, bool released = false) {
		if (was.stuck) {
			out.event(Category::AiNavigation, "freed", tick, was.subject(id)).id("player", id).integer("team", was.team)
				.object("object", was.object).text("type", was.type).text("why", why);
		}
		if (was.target >= 0) {
			out.event(Category::AiCombat, "target", tick, was.subject(id)).id("player", id).integer("team", was.team)
				.object("object", was.object).text("type", was.type).none("target").none("target_team").none("target_object")
				.none("target_type").text("why", why);
		}
		if (was.engagement.target) {
			out.event(Category::AiAntiAir, "engage", tick, was.subject(id)).id("player", id).integer("team", was.team)
				.object("object", was.object).text("type", was.type).none("target").text("why", released ? "released" : why);
		}
		if (antiAir) {
			m_world.followedBot(id).airTarget = 0;
		}
		was = {};
	};
	for (auto it = m_recordedBots.begin(); it != m_recordedBots.end();) {
		const auto p = m_playerIndex.find(it->first);
		const bool there = p != m_playerIndex.end() && m_players[p->second].created == it->second.created;
		if (there && m_bots.count(it->first)) {
			++it;
			continue;
		}
		end(it->first, it->second, "gone", there);
		it = m_recordedBots.erase(it);
	}
	static const std::string kNone;
	const auto typeOf = [this](uint32_t id) -> const std::string& {
		const world::Object* object = id ? m_world.objects().find(id) : nullptr;
		return object && object->objectTemplate() ? object->objectTemplate()->name() : kNone;
	};
	for (const auto& [id, bot] : m_bots) {
		const auto p = m_playerIndex.find(id);
		if (p == m_playerIndex.end()) {
			continue;
		}
		const GameWorld::PlayerInfo& self = m_players[p->second];
		RecordedBot& was = m_recordedBots[id];
		const ai::PathFollower& follower = bot.follower;
		const ai::PathFollower::Counts& counts = follower.counts();
		if (!self.alive || counts.stuck < was.counts.stuck || counts.freed < was.counts.freed) {
			end(id, was, "dead"); // the bot was made anew, its counts with it
		}
		was.created = self.created;
		was.team = self.team;
		if (!self.alive) {
			continue;
		}
		const uint32_t object = self.vehicle ? self.vehicle : self.soldier;
		if (object != was.object) {
			was.object = object;
			was.type = typeOf(object);
		}
		const telemetry::Subject subject = was.subject(id);

		if (combat && bot.target != was.target) {
			was.target = bot.target;
			const auto t = bot.target >= 0 ? m_playerIndex.find(bot.target) : m_playerIndex.end();
			const GameWorld::PlayerInfo* target = t != m_playerIndex.end() ? &m_players[t->second] : nullptr;
			const uint32_t aimedAt = !target ? 0 : target->vehicle ? target->vehicle : target->soldier;
			auto event = out.event(Category::AiCombat, "target", tick, subject);
			event.id("player", id).integer("team", self.team).object("object", object).text("type", was.type)
				.id("target", bot.target).id("target_team", target ? target->team : -1).object("target_object", aimedAt)
				.text("target_type", typeOf(aimedAt)).none("why");
		}
		if (antiAir) {
			recordEngagement(id, bot, self, was);
		}
		if (!navigation) {
			continue;
		}
		const physics::Vec3 at = moverPosition(self);

		// The flag goes up and down in turns, so the counts say in which order.
		for (uint32_t left = (counts.stuck - was.counts.stuck) + (counts.freed - was.counts.freed); left > 0; --left) {
			was.stuck = !was.stuck;
			auto event = out.event(Category::AiNavigation, was.stuck ? "stuck" : "freed", tick, subject);
			event.id("player", id).integer("team", self.team).object("object", object).text("type", was.type)
				.flag("driving", self.driving).real("x", at.x).real("y", at.y).real("z", at.z);
			if (!was.stuck) {
				event.text("why", left > 2 ? "" : nameOf(counts.freedBy)); // only the last one's is kept
			}
		}
		was.counts = counts;

		const char* route = follower.lost() ? "lost" : follower.failed() ? "failed" : follower.planned() ? "found" : "none";
		const ai::Vec3& goal = follower.goal();
		const float dx = goal.x - was.goal.x, dy = goal.y - was.goal.y, dz = goal.z - was.goal.z;
		// While it searches or is stuck, the route is still what it was.
		if (!follower.searching() && !follower.stuck()
			&& (was.route != route || (follower.planned() && dx * dx + dy * dy + dz * dz > 1))) {
			was.route = route;
			was.goal = goal;
			auto event = out.event(Category::AiNavigation, "route", tick, subject);
			event.id("player", id).integer("team", self.team).object("object", object).text("type", was.type)
				.flag("driving", self.driving).text("route", route);
			if (follower.planned() || follower.lost()) {
				event.real("goal_x", goal.x).real("goal_y", goal.y).real("goal_z", goal.z);
			} else {
				event.none("goal_x").none("goal_y").none("goal_z");
			}
			event.integer("waypoints", static_cast<int64_t>(follower.waypoints().size())).integer("plans", counts.plans);
		}

		if (sample && out.wants(Category::AiNavigation, subject)) {
			const SoldierInput& input = bot.lastInput;
			out.event(Category::AiNavigation, "move", tick, subject).id("player", id).integer("team", self.team)
				.object("object", object).text("type", was.type).id("seat", self.vehicle ? self.seat : -1)
				.flag("driving", self.driving).real("x", at.x).real("y", at.y).real("z", at.z).real("yaw", self.yaw)
				.real("throttle", input.throttle).real("strafe", input.strafe).flag("sprint", input.sprint)
				.text("behaviour", bot.behaviour).text("route", was.route).flag("stuck", was.stuck)
				.integer("plans", counts.plans);
		}
	}
}

bool BotManager::isAircraft(uint32_t vehicle) const
{
	const world::Object* object = vehicle ? m_world.objects().find(vehicle) : nullptr;
	return object && object->objectTemplate() && !m_world.isTitan(vehicle)
		&& (m_settings.typeFlags(aiTemplateOf(object->objectTemplate()->name())) & kITAir) != 0;
}

// Each aircraft with somebody aboard, when what threatens it changes.
void BotManager::recordAircraft()
{
	telemetry::Recorder& out = *m_world.recorder();
	const uint32_t tick = m_world.ticks();
	std::map<uint32_t, RecordedAircraft> now;
	for (const GameWorld::PlayerInfo& p : m_players) {
		if (p.alive && p.vehicle && !now.count(p.vehicle) && isAircraft(p.vehicle)) {
			now[p.vehicle] = {m_world.objects().find(p.vehicle)->objectTemplate()->name(), p.team, 0, false};
		}
	}
	if (!now.empty()) {
		for (const GameWorld::PlayerInfo& p : m_players) {
			const GameWorld::WeaponLockInfo lock = m_world.weaponLock(p.id);
			if (const auto it = now.find(lock.target); it != now.end() && it->second.team != p.team) {
				it->second.lock = std::max(it->second.lock, lock.state);
			}
		}
		for (const Projectile& round : m_world.projectiles()) {
			if (const auto it = now.find(round.lockedOn); round.alive && it != now.end() && it->second.team != round.team) {
				it->second.chased = true;
			}
		}
	}
	for (const auto& [id, was] : m_recordedAircraft) {
		if (!now.count(id)) {
			out.event(Category::AiAntiAir, "exposed", tick, {-1, id, was.team, was.type}).object("object", id).text("type", was.type)
				.integer("team", was.team).none("lock").none("chased");
		}
	}
	for (const auto& [id, is] : now) {
		const auto was = m_recordedAircraft.find(id);
		if (was == m_recordedAircraft.end() || was->second.lock != is.lock || was->second.chased != is.chased || was->second.team != is.team) {
			out.event(Category::AiAntiAir, "exposed", tick, {-1, id, is.team, is.type}).object("object", id).text("type", is.type)
				.integer("team", is.team).text("lock", lockName(is.lock)).flag("chased", is.chased);
		}
	}
	m_recordedAircraft = std::move(now);
}

// A bot with an enemy aircraft for a target: its weapon, its lock and why its trigger is up, when one changes.
void BotManager::recordEngagement(int id, const Bot& bot, const GameWorld::PlayerInfo& self, RecordedBot& was)
{
	const uint32_t tick = m_world.ticks();
	const auto t = bot.target >= 0 ? m_playerIndex.find(bot.target) : m_playerIndex.end();
	const GameWorld::PlayerInfo* target = t != m_playerIndex.end() ? &m_players[t->second] : nullptr;
	RecordedBot::Engagement now;
	if (target && target->alive && target->team != self.team && isAircraft(target->vehicle)) {
		const GameWorld::WeaponLockInfo lock = m_world.weaponLock(id);
		now.object = was.object;
		now.target = target->vehicle;
		now.seat = self.vehicle ? self.seat : -1;
		now.weapon = self.vehicle ? (bot.seatWeapon >= 0 ? bot.seatWeapon : m_world.seatWeaponIndex(self.vehicle, self.seat)) : bot.weaponSlot;
		now.lockable = lock.maxDistance > 0;
		now.lock = lock.state;
		now.lockTarget = lock.target;
		// A bot runs its plan every other tick or so; a second without is another behaviour's.
		if (bot.gate.why && bot.gate.target == now.target && bot.behaviour == "Fire" && tick - bot.gate.tick < 30) {
			now.gate = bot.gate.why;
		}
	}
	m_world.followedBot(id).airTarget = now.target; // for the shots of the tick to come
	if (now.tied() == was.engagement.tied()) {
		return;
	}
	was.engagement = now;
	telemetry::Recorder& out = *m_world.recorder();
	if (!out.wants(Category::AiAntiAir, was.subject(id))) {
		return;
	}
	std::string weapon;
	if (now.target && self.vehicle) {
		const std::vector<GameWorld::SeatLayout> seats = m_world.vehicleSeats(self.vehicle);
		if (static_cast<size_t>(self.seat) < seats.size()) {
			const GameWorld::SeatLayout& seat = seats[static_cast<size_t>(self.seat)];
			weapon = now.weapon >= 0 && static_cast<size_t>(now.weapon) < seat.weapons.size()
				? seat.weapons[static_cast<size_t>(now.weapon)].weapon : seat.weapon;
		}
	} else if (now.target) {
		weapon = weaponName(self, now.weapon);
	}
	auto event = out.event(Category::AiAntiAir, "engage", tick, was.subject(id));
	event.id("player", id).integer("team", self.team).object("object", was.object).text("type", was.type);
	if (!now.target) {
		event.none("target").none("why");
		return;
	}
	event.id("seat", now.seat).id("target", bot.target).object("target_object", now.target)
		.text("target_type", m_world.objects().find(now.target)->objectTemplate()->name())
		.real("distance", std::sqrt(physics::lengthSquared(target->position - self.position))).text("weapon", weapon)
		.flag("lockable", now.lockable).text("lock", lockName(now.lock)).object("lock_target", now.lockTarget).text("gate", now.gate);
}

// think() has weighed the ways out of a vehicle: what was chosen in danger, and the behaviour that then ran.
void BotManager::recordBailOut(Bot& bot, const GameWorld::PlayerInfo& self, const ai::VehicleSetup& setup, int running)
{
	const Bot::BailOutChoice made = *bot.bailOut;
	bot.bailOut.reset();
	RecordedBot& was = m_recordedBots[self.id];
	if (!was.created) {
		was.created = self.created; // its first tick: recordBots comes after
	}
	const world::Object* vehicle = m_world.objects().find(self.vehicle);
	if (was.created != self.created || !vehicle || !vehicle->objectTemplate()) {
		return;
	}
	GameWorld::FollowedBot& followed = m_world.followedBot(self.id);
	if (followed.danger != self.vehicle) {
		m_world.endDanger(self.id, "left");
	}
	was.team = self.team;
	was.object = self.vehicle;
	was.type = vehicle->objectTemplate()->name();
	if (!made.critical && !made.strike && !made.ordered) {
		m_world.endDanger(self.id, "over");
		return;
	}
	const uint32_t tick = m_world.ticks();
	if (!followed.danger) {
		followed = {followed.airTarget, self.vehicle, tick, 0, self.team, was.type};
	}
	++followed.dangerDecisions;
	float change = 0;
	for (size_t i = 0; i < setup.behaviours.size(); ++i) {
		if (setup.behaviours[i].pattern.rfind("BBPChange", 0) == 0) {
			change = bot.arbitration.urgency[i];
		}
	}
	m_world.recorder()->event(Category::AiBailOut, "decision", tick, was.subject(self.id)).id("player", self.id).integer("team", self.team)
		.object("object", self.vehicle).text("type", was.type).id("seat", self.seat).integer("aboard", made.aboard)
		.real("health", made.health).flag("critical", made.critical).flag("strike", made.strike).flag("ordered", made.ordered)
		.text("choice", made.choice).real("leave", made.leave).real("current", made.current).real("urgency", change)
		.text("behaviour", bot.behaviour)
		.real("behaviour_urgency", running >= 0 ? bot.arbitration.urgency[static_cast<size_t>(running)] : 0.0f);
}

} // namespace dice::hfe::game
