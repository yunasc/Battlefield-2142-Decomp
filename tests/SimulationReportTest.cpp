// The --simulate report's lines and BF2142_WORLD_SEED (src/Main/SimulationReport.h).
#include "Main/SimulationReport.h"
#include "TestMain.h"

using namespace dice::hfe;

TEST(SimulationReport_WorldSeedIsStrict)
{
	CHECK(simreport::parseWorldSeed("1") == 1u);
	CHECK(simreport::parseWorldSeed("1973272912") == 0x759dc150u); // GameWorld's own
	CHECK(simreport::parseWorldSeed("2147483646") == 2147483646u);
	for (const char* bad : {"", "0", "-1", "+1", " 1", "1 ", "0x10", "12a", "2147483647", "4294967297", "99999999999999999999"}) {
		CHECK(!simreport::parseWorldSeed(bad));
	}
}

TEST(SimulationReport_StartLine)
{
	simreport::Start start;
	start.worldSeed = 1973272912;
	start.aiSeed = 4294967295u;
	start.spawnSeed = 43;
	start.mod = "mods/a\"b\\c\n";
	start.level = "Camp_Gibraltar";
	start.mode = "gpm_sp";
	start.size = 32;
	start.bots = 47;
	start.skill = 0.85f; // a float, as the bots' settings hold it
	start.play = 2;
	start.loadMs = 1234.5;
	CHECK(simreport::startLine(start) ==
		"SIMLAB-START {\"v\":1,\"world_seed\":1973272912,\"ai_seed\":4294967295,\"spawn_seed\":43,"
		"\"mod\":\"mods/a\\\"b\\\\c\\u000a\",\"level\":\"Camp_Gibraltar\",\"mode\":\"gpm_sp\",\"size\":32,\"bots\":47,"
		"\"skill\":0.85,\"play\":2,\"enhanced\":false,\"load_ms\":1234.5}");
}

TEST(SimulationReport_DisabledIsStrictAndSaid)
{
	const auto areas = simreport::parseDisabled("synthetic_areas"), goal = simreport::parseDisabled("nearest_flag_goal");
	CHECK(areas && areas->syntheticAreas && !areas->nearestFlagGoal);
	CHECK(goal && !goal->syntheticAreas && goal->nearestFlagGoal);
	const auto both = simreport::parseDisabled("nearest_flag_goal,synthetic_areas");
	CHECK(both && both->text() == "synthetic_areas,nearest_flag_goal"); // in one order
	for (const char* bad : {"", ",", "synthetic_areas,", "areas", "synthetic_areas nearest_flag_goal", "Synthetic_areas", "0"}) {
		CHECK(!simreport::parseDisabled(bad));
	}
	simreport::Start start;
	CHECK(!simreport::Disabled {}.any() && simreport::startLine(start).find("disabled") == std::string::npos);
	start.disabled = goal->text();
	CHECK(simreport::startLine(start).find("\"enhanced\":false,\"disabled\":\"nearest_flag_goal\",\"load_ms\"") != std::string::npos);
}

TEST(SimulationReport_EndLine)
{
	simreport::End end;
	end.ticks = end.requestedTicks = 7200;
	end.simMs = 15000;
	end.tickets[0] = 250;
	end.tickets[1] = 221.5;
	end.fingerprint = 0x00ab4bfd7a47450aull;
	CHECK(simreport::endLine(end) ==
		"SIMLAB-END {\"v\":1,\"ticks\":7200,\"requested_ticks\":7200,\"reason\":\"time\",\"round_ended\":false,"
		"\"sim_ms\":15000,\"tickets\":[250,221.5],\"fingerprint\":\"00ab4bfd7a47450a\"}");
	end.ticks = 60;
	end.nextMap = end.roundEnded = true;
	const std::string line = simreport::endLine(end);
	CHECK(line.find("\"ticks\":60,") != std::string::npos);
	CHECK(line.find("\"reason\":\"round_end\",\"round_ended\":true") != std::string::npos);
	end.roundEnded = false; // left for the next map with the round still on: no end of a round
	CHECK(simreport::endLine(end).find("\"reason\":\"next_map\",\"round_ended\":false") != std::string::npos);
	end.nextMap = false;
	end.roundEnded = true; // over early, but its ticks went on to the last
	CHECK(simreport::endLine(end).find("\"reason\":\"time\",\"round_ended\":true") != std::string::npos);
}
