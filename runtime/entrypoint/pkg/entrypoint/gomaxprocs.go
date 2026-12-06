package entrypoint

import (
	"bufio"
	"math"
	"os"
	"path"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
)

// Go before 1.25 sizes GOMAXPROCS, and with it the parallelism of `go build`
// and `go test`, from the host's cores and ignores the container's CPU limit.
// Task images pin such toolchains, so a container capped at 4 CPUs on a
// 256-core host runs 256 Ps: timing-sensitive tests fail on correct code and
// grading crawls. The entrypoint exports the limit before anything starts, so
// the daemon, the scripts it runs as the runner, the agent and the evaluator
// all inherit it.

// gomaxprocsEnv is the variable the Go runtime reads.
const gomaxprocsEnv = "GOMAXPROCS"

// cgroupRoot and procSelfCgroup locate the container's cgroup. Tests replace them.
var (
	cgroupRoot     = "/sys/fs/cgroup"
	procSelfCgroup = "/proc/self/cgroup"
)

// setGOMAXPROCS exports GOMAXPROCS as the container's CPU limit, rounded down,
// at least 1 and at most the CPUs the process may run on. A value the image or
// the caller set is kept, and without a limit GOMAXPROCS stays unset.
func setGOMAXPROCS() {
	if os.Getenv(gomaxprocsEnv) != "" {
		return
	}
	limit, ok := cpuLimit()
	if !ok {
		return
	}
	n := strconv.Itoa(gomaxprocs(limit, runtime.NumCPU()))
	if err := os.Setenv(gomaxprocsEnv, n); err != nil {
		logger.Warn("Failed to set GOMAXPROCS", "err", err)
		return
	}
	logger.Info("GOMAXPROCS from the CPU limit", "cpus", limit, "GOMAXPROCS", n)
}

// gomaxprocs is limit rounded down, clamped to [1, cpus].
func gomaxprocs(limit float64, cpus int) int {
	return max(1, min(int(math.Floor(limit)), cpus))
}

// cpuLimit returns the CPU limit of the process's cgroup, in CPUs, and false
// when it has none.
func cpuLimit() (float64, bool) {
	if limit, ok := cpuLimitV2(); ok {
		return limit, true
	}
	return cpuLimitV1()
}

// cpuLimitV2 reads cpu.max of the process's cgroup and of each parent up to
// the mount's root, and returns the lowest limit. Without a private cgroup
// namespace the mount shows the host's hierarchy, and the process's own cgroup
// is a path below it.
func cpuLimitV2() (float64, bool) {
	dir := "/"
	if own, ok := cgroupV2Path(); ok {
		dir = own
	}
	best, found := 0.0, false
	for {
		if limit, ok := readCPUMax(filepath.Join(cgroupRoot, dir, "cpu.max")); ok && (!found || limit < best) {
			best, found = limit, true
		}
		if dir == "/" {
			return best, found
		}
		dir = path.Dir(dir)
	}
}

// cgroupV2Path returns the process's path in the cgroup v2 hierarchy, from
// its "0::" line.
func cgroupV2Path() (string, bool) {
	f, err := os.Open(procSelfCgroup)
	if err != nil {
		return "", false
	}
	defer f.Close()
	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		if p, ok := strings.CutPrefix(scanner.Text(), "0::"); ok && strings.HasPrefix(p, "/") {
			return path.Clean(p), true
		}
	}
	return "", false
}

// readCPUMax parses cpu.max, "<quota> <period>" in microseconds, where the
// quota "max" means no limit.
func readCPUMax(file string) (float64, bool) {
	data, err := os.ReadFile(file)
	if err != nil {
		return 0, false
	}
	fields := strings.Fields(string(data))
	if len(fields) != 2 || fields[0] == "max" {
		return 0, false
	}
	return ratio(fields[0], fields[1])
}

// cpuLimitV1 reads the CFS quota and period of a cgroup v1 cpu controller,
// mounted at the container's own cgroup; a quota of -1 means no limit.
func cpuLimitV1() (float64, bool) {
	for _, controller := range []string{"cpu", "cpu,cpuacct"} {
		dir := filepath.Join(cgroupRoot, controller)
		quota, err := os.ReadFile(filepath.Join(dir, "cpu.cfs_quota_us"))
		if err != nil {
			continue
		}
		period, err := os.ReadFile(filepath.Join(dir, "cpu.cfs_period_us"))
		if err != nil {
			continue
		}
		return ratio(strings.TrimSpace(string(quota)), strings.TrimSpace(string(period)))
	}
	return 0, false
}

// ratio is quota/period in CPUs, false unless both are positive.
func ratio(quota, period string) (float64, bool) {
	q, err := strconv.ParseInt(quota, 10, 64)
	if err != nil || q <= 0 {
		return 0, false
	}
	p, err := strconv.ParseInt(period, 10, 64)
	if err != nil || p <= 0 {
		return 0, false
	}
	return float64(q) / float64(p), true
}
