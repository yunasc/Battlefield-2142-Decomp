// A telemetry file for one test, read back line by line.
#pragma once

#include "Game/Telemetry.h"

#include <random>
#include <filesystem>
#include <fstream>
#include <string>
#include <system_error>
#include <vector>

struct TelemetryFile {
	std::filesystem::path path = std::filesystem::temp_directory_path() / ("bf2142_telemetry_" + std::to_string(std::random_device {}()) + ".jsonl");
	TelemetryFile() { remove(); }
	~TelemetryFile() { remove(); }
	void remove()
	{
		std::error_code error;
		std::filesystem::remove(path, error);
	}
	std::vector<std::string> lines() const
	{
		std::vector<std::string> out;
		std::ifstream in(path, std::ios::binary);
		for (std::string line; std::getline(in, line);) {
			out.push_back(line);
		}
		return out;
	}
	// The lines with every one of `parts` in them.
	std::vector<std::string> with(const std::vector<std::string>& parts) const
	{
		std::vector<std::string> out;
		for (const std::string& line : lines()) {
			bool all = true;
			for (const std::string& part : parts) {
				all = all && line.find(part) != std::string::npos;
			}
			if (all) {
				out.push_back(line);
			}
		}
		return out;
	}
};
