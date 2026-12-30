// The world's telemetry hooks (Telemetry.h): each is called where the thing
// happens, only while its category is recorded, and changes nothing.
#include "GameWorld.h"

#include "World/Object.h"
#include "World/ObjectTemplateManager.h"

#include <cmath>

namespace dice::hfe::game {

using telemetry::Category;
using telemetry::Subject;

namespace {

std::string_view typeOf(const world::Object* object)
{
	const world::ObjectTemplate* t = object ? object->objectTemplate() : nullptr;
	return t ? std::string_view(t->name()) : std::string_view();
}

// Where it is, null for what isn't there.
void place(telemetry::Recorder::Event& event, const world::Object* object)
{
	if (object) {
		event.real("x", object->position().x).real("y", object->position().y).real("z", object->position().z);
	} else {
		event.none("x").none("y").none("z");
	}
}

} // namespace

// At the tick's end: which vehicles came and went, and now and then how each does.
void GameWorld::recordVehicles()
{
	const bool sample = m_telemetry->sampleDue(m_ticks);
	std::string crew; // one for all
	for (const Body& body : m_bodies) {
		const world::Object* object = body.vehicle ? m_objects.find(body.object) : nullptr;
		if (!object || !object->objectTemplate()) {
			continue;
		}
		const auto [it, fresh] = m_recordedVehicles.try_emplace(body.object);
		RecordedVehicle& known = it->second;
		if (fresh) {
			known.type = object->objectTemplate()->name();
		}
		known.team = object->team();
		known.seen = m_ticks;
		const Subject subject {-1, body.object, known.team, known.type};
		if (fresh) {
			auto event = m_telemetry->event(Category::Vehicle, "appeared", m_ticks, subject);
			event.object("object", body.object).text("type", known.type).integer("team", known.team);
			place(event, object);
		}
		if (!sample || !m_telemetry->wants(Category::Vehicle, subject)) {
			continue;
		}
		crew = "[";
		for (const int id : body.occupants) {
			crew += crew.size() > 1 ? "," : "";
			crew += id < 0 ? "null" : std::to_string(id);
		}
		const float left = hitPoints(body.object);
		const bool wreck = body.wreckTime >= 0;
		const physics::Vec3& at = body.body.position;
		auto event = m_telemetry->event(Category::Vehicle, "state", m_ticks, subject);
		event.object("object", body.object).text("type", known.type).integer("team", known.team)
			.real("x", at.x).real("y", at.y).real("z", at.z)
			.real("yaw", body.body.rotation.yawPitchRoll().x)
			.real("up", body.body.rotation.transform({0, 1, 0}).y) // 1 upright, -1 on its roof
			.real("speed", std::sqrt(physics::lengthSquared(body.body.velocity)))
			.flag("wreck", wreck).real("emp", body.empLevel).raw("crew", crew += "]");
		if (left < 0 && !wreck) {
			event.none("hp"); // no armour
		} else {
			event.real("hp", left);
		}
	}
	for (auto it = m_recordedVehicles.begin(); it != m_recordedVehicles.end();) {
		if (it->second.seen == m_ticks) {
			++it;
			continue;
		}
		m_telemetry->event(Category::Vehicle, "gone", m_ticks, {-1, it->first, it->second.team, it->second.type})
			.object("object", it->first).text("type", it->second.type).integer("team", it->second.team);
		it = m_recordedVehicles.erase(it);
	}
}

void GameWorld::recordWreck(const Body& body, int attacker)
{
	const world::Object* object = m_objects.find(body.object);
	const int team = object ? object->team() : 0;
	auto event = m_telemetry->event(Category::Vehicle, "wrecked", m_ticks, {-1, body.object, team, typeOf(object)});
	event.object("object", body.object).text("type", typeOf(object)).integer("team", team).id("attacker", attacker);
	place(event, object);
}

void GameWorld::recordVehicleSpawn(const world::Object& object, const ObjectSpawner& spawner)
{
	auto event = m_telemetry->event(Category::Spawn, "vehicle", m_ticks, {-1, object.id(), object.team(), typeOf(&object)});
	event.object("object", object.id()).text("type", typeOf(&object)).integer("team", object.team())
		.object("spawner", spawner.object().id()).id("control_point", spawner.settings().controlPointId);
	place(event, &object);
}

void GameWorld::recordPlayer(const char* name, const Player& player)
{
	// An id is given again after its player left; `created` never is.
	m_telemetry->event(Category::Spawn, name, m_ticks, {player.id, 0, player.team, {}})
		.id("player", player.id).integer("created", static_cast<int64_t>(player.created))
		.integer("team", player.team).flag("ai", player.ai);
}

void GameWorld::recordSoldierSpawn(const Player& player, const world::Object& soldier, uint32_t vehicle)
{
	auto event = m_telemetry->event(Category::Spawn, "soldier", m_ticks, {player.id, soldier.id(), player.team, typeOf(&soldier)});
	event.id("player", player.id).integer("created", static_cast<int64_t>(player.created))
		.object("object", soldier.id()).text("type", typeOf(&soldier)).integer("team", player.team).flag("ai", player.ai)
		.object("vehicle", vehicle); // straight into this one
	place(event, &soldier);
}

void GameWorld::recordHit(uint32_t object, const world::ObjectTemplate* part, float before, float after, int attacker,
	const telemetry::DamageCause& cause)
{
	if (before == after) {
		return;
	}
	const world::Object* hit = m_objects.find(object);
	const Player* victim = soldierPlayer(object);
	const int player = victim ? victim->id : -1;
	const int team = victim ? victim->team : hit ? hit->team() : 0;
	auto event = m_telemetry->event(Category::Damage, "hit", m_ticks, {player, object, team, typeOf(hit)});
	event.object("object", object).id("player", player).text("type", typeOf(hit)).integer("team", team)
		.text("part", part ? std::string_view(part->name()) : std::string_view())
		.text("cause", cause.kind).real("before", before).real("after", after).real("lost", static_cast<double>(before) - after)
		.flag("destroyed", before > 0 && after <= 0).id("attacker", attacker)
		.text("weapon", cause.weapon).text("projectile", cause.projectile).object("source", cause.source);
	place(event, hit);
}

void GameWorld::recordDeath(const Player& victim, const Player* attacker)
{
	const world::Object* soldier = m_objects.find(victim.object);
	auto event = m_telemetry->event(Category::Damage, "death", m_ticks, {victim.id, victim.object, victim.team, typeOf(soldier)});
	event.id("player", victim.id).object("object", victim.object).text("type", typeOf(soldier)).integer("team", victim.team)
		.object("vehicle", victim.vehicle).id("attacker", attacker ? attacker->id : -1);
	place(event, victim.vehicle ? m_objects.find(victim.vehicle) : soldier);
}

void GameWorld::recordSeat(const char* name, const Player& player, uint32_t vehicle, int seat, int from, const char* why)
{
	const world::Object* object = m_objects.find(vehicle);
	auto event = m_telemetry->event(Category::Vehicle, name, m_ticks, {player.id, vehicle, player.team, typeOf(object)});
	event.id("player", player.id).integer("team", player.team).flag("ai", player.ai)
		.object("object", vehicle).text("type", typeOf(object)).id("seat", seat);
	if (why) {
		event.text("why", why);
	} else {
		event.id("from", from); // the seat before, in the same vehicle
	}
}

void GameWorld::recordShot(const Player& player, const std::string& weapon, bool gadget)
{
	const uint32_t shooter = player.vehicle ? player.vehicle : player.object;
	const std::string_view type = typeOf(m_objects.find(shooter));
	m_telemetry->event(Category::AiCombat, "shot", m_ticks, {player.id, shooter, player.team, type})
		.id("player", player.id).integer("team", player.team).flag("ai", player.ai).object("object", shooter)
		.text("type", type).id("seat", player.vehicle ? player.seat : -1).text("weapon", weapon).flag("gadget", gadget);
}

void GameWorld::recordLaunch(const Player& player, const Projectile& round, const std::string& weapon)
{
	const uint32_t shooter = player.vehicle ? player.vehicle : player.object;
	const std::string_view type = typeOf(m_objects.find(shooter));
	m_telemetry->event(Category::AiAntiAir, "launch", m_ticks, {player.id, shooter, player.team, type})
		.id("player", player.id).integer("team", player.team).flag("ai", player.ai).object("object", shooter)
		.text("type", type).id("seat", player.vehicle ? player.seat : -1).text("weapon", weapon)
		.text("projectile", round.settings->name).object("lock_target", player.lock.target).object("locked_on", round.lockedOn);
}

void GameWorld::recordAirShot(const Player& player, const std::string& weapon)
{
	const auto bot = m_followedBots.find(player.id);
	if (bot == m_followedBots.end() || !bot->second.airTarget) {
		return;
	}
	const uint32_t shooter = player.vehicle ? player.vehicle : player.object;
	const std::string_view type = typeOf(m_objects.find(shooter));
	m_telemetry->event(Category::AiAntiAir, "shot", m_ticks, {player.id, shooter, player.team, type})
		.id("player", player.id).integer("team", player.team).object("object", shooter).text("type", type)
		.id("seat", player.vehicle ? player.seat : -1).text("weapon", weapon).object("target_object", bot->second.airTarget);
}

void GameWorld::endDanger(int player, const char* why)
{
	const auto it = m_followedBots.find(player);
	if (it == m_followedBots.end() || !it->second.danger) {
		return;
	}
	FollowedBot& bot = it->second;
	m_telemetry->event(Category::AiBailOut, "ended", m_ticks, {player, bot.danger, bot.team, bot.type})
		.id("player", player).integer("team", bot.team).object("object", bot.danger).text("why", why)
		.integer("ticks", m_ticks - bot.dangerSince).integer("decisions", bot.dangerDecisions);
	bot.danger = 0;
}

} // namespace dice::hfe::game
