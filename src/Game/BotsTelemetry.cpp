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

} // namespace

void BotManager::recordBots()
{
	telemetry::Recorder& out = *m_world.recorder();
	const bool navigation = out.on(Category::AiNavigation), combat = out.on(Category::AiCombat);
	if (!navigation && !combat) {
		return;
	}
	const uint32_t tick = m_world.ticks();
	const bool sample = navigation && out.sampleDue(tick);
	// A bot's death, its going or its number given to another ends what was under way.
	const auto end = [&](int id, RecordedBot& was, const char* why) {
		if (was.stuck) {
			out.event(Category::AiNavigation, "freed", tick, was.subject(id)).id("player", id).integer("team", was.team)
				.object("object", was.object).text("type", was.type).text("why", why);
		}
		if (was.target >= 0) {
			out.event(Category::AiCombat, "target", tick, was.subject(id)).id("player", id).integer("team", was.team)
				.object("object", was.object).text("type", was.type).none("target").none("target_team").none("target_object")
				.none("target_type").text("why", why);
		}
		was = {};
	};
	for (auto it = m_recordedBots.begin(); it != m_recordedBots.end();) {
		const auto p = m_playerIndex.find(it->first);
		if (m_bots.count(it->first) && p != m_playerIndex.end() && m_players[p->second].created == it->second.created) {
			++it;
			continue;
		}
		end(it->first, it->second, "gone");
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

} // namespace dice::hfe::game
