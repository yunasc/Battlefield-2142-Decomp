#!/usr/bin/env bash
# Not retail: finds what the enhanced mode costs a frame on this machine's GPU
# (Metal on a Mac, Vulkan on Linux and Windows). Plays one demo again and
# again, each time with one part of the enhanced mode off, and writes
# everything to enhanced-perf-<host>/, with summary.txt to send back. From
# the repository's root (beside source/):
#
#   bash tools/enhanced-perf.sh --game "$PWD/source/Battlefield 2142"
#
# Without --demo it records its own the first time: a headless bot round
# (--simulate, --enhanced, so its camera file films the bots) of --level
# (Cerbere_Landing) in gpm_sp with --bots (15) for 120 s of game time, into
# ./Demos/enhanced-perf.bf2142demo and its camera file, and plays that one
# from then on (delete them to record again). --demo <name> plays one of
# yours instead (./Demos/<name>.bf2142demo with its camera file; see the
# README's Demos section).
#
# 1. The frame rate: each mode plays the demo for --seconds (45) with
#    BF2142_FRAME_STATS=5, the first 10 s left out, and presents without
#    vsync (BF2142_PRESENT_MODE=immediate, else mailbox), so a frame shows
#    its own cost and not 40 = 120 / 3. The table gives the fps, the frame's
#    mean and 95th percentile, and the CPU's main stages: "acquire" is the
#    wait for the swapchain (large: the GPU is the limit), "draw" the
#    recording of the frame, "enhanced" of the enhanced prepass, "ticks" the
#    simulation.
#    Modes: retail (enhanced.enabled 0); enhanced (on, particleShadows 0, as
#    in the 40 fps report); then enhanced with one part off: ssao, taa, csm,
#    softShadows, staticShadows; "passes off" (ssao, taa, csm off: the
#    enhanced mode's other costs); "passes and extras off" (also
#    particleLights, glowOcclusion, actorRange, titanHullLods, clearWater,
#    lightRank off); and retail and enhanced again with --nosound (the
#    enhanced mode's sound occlusion).
# 2. The GPU's time a pass (the static cascade atlas, in the frames it is
#    drawn again, apart from the dynamic one): retail and enhanced again with
#    BF2142_GPU_PASS_STATS=5 (src/Render/GpuPassStats.h). Each pass is
#    submitted alone and waited for, so these runs' frame rate is lower and
#    left out; their pass times (ms mean/p95/max) are what they're for.
#
# Options: --seconds N (45), --only "<mode> ...": just those modes. The
# window takes the game's own video settings.
set -u -o pipefail

GAME="${BF2142_GAME_DIR:-}"
DEMO=""
LEVEL="Cerbere_Landing"
BOTS=15
RUN_SECONDS=45
ONLY=""
while [ $# -gt 0 ]; do
	case "$1" in
	--game) GAME="$2"; shift 2 ;;
	--demo) DEMO="$2"; shift 2 ;;
	--level) LEVEL="$2"; shift 2 ;;
	--bots) BOTS="$2"; shift 2 ;;
	--seconds) RUN_SECONDS="$2"; shift 2 ;;
	--only) ONLY="$2"; shift 2 ;;
	*) echo "unknown option $1" >&2; exit 2 ;;
	esac
done
if [ -z "$GAME" ]; then
	echo "usage: bash tools/enhanced-perf.sh --game <game folder> [--demo <name>] [--level <name>] [--bots N] [--seconds N] [--only \"modes\"]" >&2
	exit 2
fi
RUN_DIR="$PWD"

REPO="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)" || exit 1
BUILD="$REPO/build/release"
[ -f "$BUILD/build.ninja" ] || cmake -S "$REPO" -B "$BUILD" -G Ninja -DCMAKE_BUILD_TYPE=Release || exit 1
ninja -C "$BUILD" bf2142 || exit 1
GAME_BIN="$BUILD/src/Main/bf2142"

# The demo: the one named, else our own, recorded once.
if [ -z "$DEMO" ]; then
	DEMO="enhanced-perf"
	if [ ! -f "Demos/$DEMO.bf2142demo" ]; then
		mkdir -p Demos
		echo "== recording Demos/$DEMO.bf2142demo: $LEVEL, gpm_sp, $BOTS bots, 120 s of game time (headless)"
		"$GAME_BIN" --game "$GAME" +level "$LEVEL" +gameMode gpm_sp +mapSize 16 --bots "$BOTS" --simulate 120 --enhanced \
			--record-demo "$DEMO" >"Demos/$DEMO-record.log" 2>&1 || { echo "recording failed, see Demos/$DEMO-record.log" >&2; exit 1; }
	fi
fi
CAMERA="Demos/$DEMO-def.bf2142cam"
[ -f "$CAMERA" ] || CAMERA="Demos/$DEMO.bf2142demo-def.bf2142cam"
if [ ! -f "Demos/$DEMO.bf2142demo" ] || [ ! -f "$CAMERA" ]; then
	echo "no Demos/$DEMO.bf2142demo with its camera file here (run from the repository's root; without --demo the script records its own)" >&2
	exit 1
fi

OUT="$RUN_DIR/enhanced-perf-$(hostname -s 2>/dev/null || hostname)"
mkdir -p "$OUT"
SUMMARY="$OUT/summary.txt"
BRANCH="$(git -C "$REPO" rev-parse --abbrev-ref HEAD)"
{
	echo "# Enhanced mode cost, $(date '+%Y-%m-%d %H:%M'), $BRANCH at $(git -C "$REPO" rev-parse --short HEAD), demo $DEMO, $RUN_SECONDS s a mode"
	uname -srm
	if command -v sw_vers >/dev/null 2>&1; then
		sw_vers -productVersion
		sysctl -n machdep.cpu.brand_string 2>/dev/null
	fi
	if command -v nvidia-smi >/dev/null 2>&1; then
		nvidia-smi --query-gpu=name,driver_version --format=csv,noheader
	fi
	echo
} >"$SUMMARY"

ENH="+enhanced.enabled 1 +enhanced.particleShadows 0"
EXTRAS_OFF="+enhanced.particleLights 0 +enhanced.glowOcclusion 0 +enhanced.actorRange 0 +enhanced.titanHullLods 0 +enhanced.clearWater 0 +enhanced.lightRank 0"
opts_for() {
	case "$1" in
	retail) echo "+enhanced.enabled 0" ;;
	enhanced) echo "$ENH" ;;
	no-ssao) echo "$ENH +enhanced.ssao 0" ;;
	no-taa) echo "$ENH +enhanced.taa 0" ;;
	no-csm) echo "$ENH +enhanced.csm 0" ;;
	no-soft) echo "$ENH +enhanced.softShadows 0" ;;
	no-static) echo "$ENH +enhanced.staticShadows 0" ;;
	passes-off) echo "$ENH +enhanced.ssao 0 +enhanced.taa 0 +enhanced.csm 0" ;;
	all-off) echo "$ENH +enhanced.ssao 0 +enhanced.taa 0 +enhanced.csm 0 $EXTRAS_OFF" ;;
	retail-nosound) echo "--nosound +enhanced.enabled 0" ;;
	enhanced-nosound) echo "--nosound $ENH" ;;
	esac
}
FPS_MODES="retail enhanced no-ssao no-taa no-csm no-soft no-static passes-off all-off retail-nosound enhanced-nosound"
PASS_MODES="retail enhanced"
wanted() { [ -z "$ONLY" ] || [[ " $ONLY " == *" $1 "* ]]; }

# Plays the demo with the mode's options and the environment given; the log to $2.
play() {
	local mode="$1" log="$2"
	shift 2
	echo "== $mode, $RUN_SECONDS s"
	# shellcheck disable=SC2046
	(cd "$RUN_DIR" && env "$@" "$GAME_BIN" --game "$GAME" --demo "$DEMO" --demo-camera "$CAMERA" $(opts_for "$mode")) >"$log" 2>&1 &
	local pid=$! waited=0
	while [ "$waited" -lt "$RUN_SECONDS" ] && kill -0 "$pid" 2>/dev/null; do
		sleep 1
		waited=$((waited + 1))
	done
	kill "$pid" 2>/dev/null
	wait "$pid" 2>/dev/null
}

{
	echo "## Frame rate, no vsync, first 10 s left out (ms are means over the run; frame p95 is the worst window's)"
	printf '%-17s %7s %7s %7s %8s %7s %7s %8s %7s\n' mode fps frame p95 acquire draw ticks enhanced shadows
} >>"$SUMMARY"
for mode in $FPS_MODES; do
	wanted "$mode" || continue
	log="$OUT/fps-$mode.txt"
	play "$mode" "$log" BF2142_FRAME_STATS=5 BF2142_PRESENT_MODE=immediate
	grep '^gpu: ' "$log" | head -1 | sed "s/^/  $mode: /" >>"$OUT/drivers.txt"
	# frame-stats: 5.0 s, 600 frames, 120.0 fps, 0 over 50 ms; ms mean/p95/max: frame 8.33/8.50/9.1 events ...
	grep '^frame-stats:' "$log" | awk -v mode="$mode" '
		NR > 2 {
			fps += $6
			for (i = 1; i < NF; ++i) {
				if ($(i + 1) !~ /^[0-9.]+\/[0-9.]+\/[0-9.]+$/) continue
				split($(i + 1), f, "/")
				mean[$i] += f[1]
				if ($i == "frame" && f[2] > p95) p95 = f[2]
			}
			n++
		}
		END {
			if (!n) { printf "%-17s %s\n", mode, "no stats (see fps-" mode ".txt)"; exit }
			printf "%-17s %7.1f %7.2f %7.2f %8.2f %7.2f %7.2f %8.2f %7.2f\n", mode, fps / n, mean["frame"] / n, p95,
				mean["acquire"] / n, mean["draw"] / n, mean["ticks"] / n, mean["enhanced"] / n, mean["shadows"] / n
		}' >>"$SUMMARY"
done
{
	echo
	[ -f "$OUT/drivers.txt" ] && { echo "Present mode per run:"; cat "$OUT/drivers.txt"; echo; }
	echo "## GPU time a pass (BF2142_GPU_PASS_STATS; frame rate of these runs not valid), last full report of each run"
} >>"$SUMMARY"
for mode in $PASS_MODES; do
	wanted "gpu-$mode" || wanted "$mode" || continue
	log="$OUT/gpu-$mode.txt"
	play "$mode" "$log" BF2142_GPU_PASS_STATS=5 BF2142_PRESENT_MODE=immediate
	line="$(grep '^gpu-pass-stats:' "$log" | tail -2 | head -1)"
	echo "$mode: ${line:-no stats (see gpu-$mode.txt)}" >>"$SUMMARY"
done

echo
cat "$SUMMARY"
echo "Everything is in $OUT/. Send back $SUMMARY."
