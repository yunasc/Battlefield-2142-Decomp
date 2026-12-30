// What a local --simulate run says of itself, for tools/simlab: a
// SIMLAB-START line as the round begins and a SIMLAB-END line as the last
// one printed, each followed by one JSON object. The seeds are the words the
// generators were made from, not the environment read again. Not retail.
#pragma once

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <optional>
#include <string>

namespace dice::hfe::simreport {

// BF2142_WORLD_SEED: decimal, 1 to 2^31 - 2, nothing else in the text. The
// world's generator (Game/Random.h, lehmerNext) works modulo 2^31 - 1, where
// 0 and the modulus itself never leave their state.
inline std::optional<uint32_t> parseWorldSeed(const std::string& text)
{
	uint64_t value = 0;
	if (text.empty() || text.size() > 10) {
		return std::nullopt;
	}
	for (const char c : text) {
		if (c < '0' || c > '9') {
			return std::nullopt;
		}
		value = value * 10 + static_cast<uint64_t>(c - '0');
	}
	if (value < 1 || value > 2147483646u) {
		return std::nullopt;
	}
	return static_cast<uint32_t>(value);
}

// --lab-disable <a,b>: what an experiment switches off (BotSettings), in the headless rounds of our own only.
struct Disabled {
	bool syntheticAreas = false;
	bool nearestFlagGoal = false;
	bool any() const { return syntheticAreas || nearestFlagGoal; }
	std::string text() const
	{
		return std::string(syntheticAreas ? "synthetic_areas" : "") + (syntheticAreas && nearestFlagGoal ? "," : "")
			+ (nearestFlagGoal ? "nearest_flag_goal" : "");
	}
};

inline std::optional<Disabled> parseDisabled(const std::string& text)
{
	Disabled out;
	for (size_t from = 0; from <= text.size();) {
		const size_t comma = std::min(text.find(',', from), text.size());
		const std::string name = text.substr(from, comma - from);
		if (name != "synthetic_areas" && name != "nearest_flag_goal") {
			return std::nullopt;
		}
		(name == "synthetic_areas" ? out.syntheticAreas : out.nearestFlagGoal) = true;
		from = comma + 1;
	}
	return out;
}

inline std::string quoted(const std::string& text)
{
	std::string out = "\"";
	for (const char c : text) {
		if (c == '"' || c == '\\') {
			out += '\\';
			out += c;
		} else if (static_cast<unsigned char>(c) < 0x20) {
			char code[8];
			std::snprintf(code, sizeof code, "\\u%04x", static_cast<unsigned>(static_cast<unsigned char>(c)));
			out += code;
		} else {
			out += c;
		}
	}
	return out + "\"";
}

inline std::string number(double value)
{
	char text[32];
	std::snprintf(text, sizeof text, "%.6g", value);
	return text;
}

struct Start {
	uint32_t worldSeed = 0, aiSeed = 0, spawnSeed = 0;
	std::string mod, level, mode;
	int size = 0;
	int bots = 0; // those in the round, not those asked for
	double skill = 0;
	int play = 0; // the local player's team, 0 without one
	bool enhanced = false;
	std::string disabled; // Disabled::text; said only when there is any
	double loadMs = 0; // from the program's start to this line
};

inline std::string startLine(const Start& s)
{
	return "SIMLAB-START {\"v\":1,\"world_seed\":" + std::to_string(s.worldSeed) + ",\"ai_seed\":" + std::to_string(s.aiSeed)
		+ ",\"spawn_seed\":" + std::to_string(s.spawnSeed) + ",\"mod\":" + quoted(s.mod) + ",\"level\":" + quoted(s.level)
		+ ",\"mode\":" + quoted(s.mode) + ",\"size\":" + std::to_string(s.size) + ",\"bots\":" + std::to_string(s.bots)
		+ ",\"skill\":" + number(s.skill) + ",\"play\":" + std::to_string(s.play)
		+ ",\"enhanced\":" + (s.enhanced ? "true" : "false") + (s.disabled.empty() ? "" : ",\"disabled\":" + quoted(s.disabled)) + ",\"load_ms\":" + number(s.loadMs) + "}";
}

struct End {
	long ticks = 0, requestedTicks = 0;
	bool nextMap = false;    // the loop left for the next map before its time (an admin may ask for it with the round still on)
	bool roundEnded = false; // the round was over by the end (its ticks go on)
	double simMs = 0;
	double tickets[2] = {}; // PAC, EU
	uint64_t fingerprint = 0; // GameWorld::stateFingerprint
};

inline std::string endLine(const End& e)
{
	char fingerprint[24];
	std::snprintf(fingerprint, sizeof fingerprint, "%016llx", static_cast<unsigned long long>(e.fingerprint));
	return "SIMLAB-END {\"v\":1,\"ticks\":" + std::to_string(e.ticks) + ",\"requested_ticks\":" + std::to_string(e.requestedTicks)
		+ ",\"reason\":" + (e.nextMap ? e.roundEnded ? "\"round_end\"" : "\"next_map\"" : "\"time\"") + ",\"round_ended\":" + (e.roundEnded ? "true" : "false")
		+ ",\"sim_ms\":" + number(e.simMs) + ",\"tickets\":[" + number(e.tickets[0]) + "," + number(e.tickets[1])
		+ "],\"fingerprint\":\"" + fingerprint + "\"}";
}

// The line whole: what was printed before goes out first, so that a full
// buffer can't split it.
inline void print(const std::string& line)
{
	std::fflush(stdout);
	std::printf("%s\n", line.c_str());
	std::fflush(stdout);
}

} // namespace dice::hfe::simreport
