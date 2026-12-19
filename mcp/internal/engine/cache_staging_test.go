//go:build darwin || dragonfly || freebsd || illumos || linux || netbsd || openbsd

package engine

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// newStagingCacheDir returns a cache directory path whose private parent exists.
func newStagingCacheDir(t *testing.T) string {
	t.Helper()
	parent := cacheParentDir(t.TempDir())
	if err := ensurePrivateParentDir(parent); err != nil {
		t.Fatal(err)
	}
	return filepath.Join(parent, "v1")
}

func skipIfRoot(t *testing.T) {
	t.Helper()
	if os.Geteuid() == 0 {
		t.Skip("permission checks do not apply to root")
	}
}

func mustWriteEmpty(t *testing.T, path string) {
	t.Helper()
	if err := os.WriteFile(path, nil, 0o600); err != nil {
		t.Fatal(err)
	}
}

func mustMkdir(t *testing.T, path string) {
	t.Helper()
	if err := os.MkdirAll(path, 0o700); err != nil {
		t.Fatal(err)
	}
}

func mustExist(t *testing.T, path string) {
	t.Helper()
	if _, err := os.Lstat(path); err != nil {
		t.Fatalf("%s should still exist: %v", path, err)
	}
}

func mustNotExist(t *testing.T, path string) {
	t.Helper()
	if _, err := os.Lstat(path); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("%s should have been removed: %v", path, err)
	}
}

// holdOwnerLock locks path through its own descriptor, the way a live
// extractor holds its stage's ownership file.
func holdOwnerLock(t *testing.T, path string) *os.File {
	t.Helper()
	file, err := os.OpenFile(path, os.O_RDWR, 0)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	locked, err := tryLockCacheFile(file)
	if err != nil || !locked {
		t.Fatalf("lock %s: locked=%v err=%v", path, locked, err)
	}
	return file
}

func TestReclaimCacheStagesMissingParent(t *testing.T) {
	cacheDir := filepath.Join(t.TempDir(), "missing", "v1")
	if err := reclaimCacheStages(cacheDir); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("reclaim with missing parent: got %v, want not-exist error", err)
	}
}

func TestReclaimCacheStagesOnlyRemovesUnlockedOwnedStages(t *testing.T) {
	cacheDir := newStagingCacheDir(t)
	parent := filepath.Dir(cacheDir)
	at := func(name string) string { return filepath.Join(parent, name) }

	// Abandoned: unlocked ownership file plus its stage.
	mustWriteEmpty(t, at("v1.tmp-dead.lock"))
	mustMkdir(t, at("v1.tmp-dead/lib"))
	mustWriteEmpty(t, at("v1.tmp-dead/lib/env.py"))
	// Live: another descriptor holds the ownership lock.
	mustWriteEmpty(t, at("v1.tmp-live.lock"))
	mustMkdir(t, at("v1.tmp-live"))
	holdOwnerLock(t, at("v1.tmp-live.lock"))
	// A directory named like an ownership file is not one.
	mustMkdir(t, at("v1.tmp-dir.lock"))
	mustMkdir(t, at("v1.tmp-dir"))
	// A symlinked ownership file is never followed.
	mustWriteEmpty(t, at("target"))
	if err := os.Symlink(at("target"), at("v1.tmp-link.lock")); err != nil {
		t.Fatal(err)
	}
	mustMkdir(t, at("v1.tmp-link"))
	// Another version's stages belong to another cache directory.
	mustWriteEmpty(t, at("v2.tmp-other.lock"))
	mustMkdir(t, at("v2.tmp-other"))
	// Stage-like names without the .lock suffix are not registrations.
	mustWriteEmpty(t, at("v1.tmp-nolock"))

	if err := reclaimCacheStages(cacheDir); err != nil {
		t.Fatalf("reclaim: %v", err)
	}

	mustNotExist(t, at("v1.tmp-dead.lock"))
	mustNotExist(t, at("v1.tmp-dead"))
	for _, name := range []string{
		"v1.tmp-live.lock", "v1.tmp-live",
		"v1.tmp-dir.lock", "v1.tmp-dir",
		"v1.tmp-link.lock", "v1.tmp-link", "target",
		"v2.tmp-other.lock", "v2.tmp-other",
		"v1.tmp-nolock",
	} {
		mustExist(t, at(name))
	}
}

func TestReclaimCacheStagesReportsUnopenableOwnerFile(t *testing.T) {
	skipIfRoot(t)
	cacheDir := newStagingCacheDir(t)
	owner := filepath.Join(filepath.Dir(cacheDir), "v1.tmp-locked-out.lock")
	mustWriteEmpty(t, owner)
	if err := os.Chmod(owner, 0); err != nil {
		t.Fatal(err)
	}
	if err := reclaimCacheStages(cacheDir); !errors.Is(err, os.ErrPermission) {
		t.Fatalf("reclaim with unreadable owner file: got %v, want permission error", err)
	}
	mustExist(t, owner)
}

func TestReclaimCacheStagesKeepsOwnerFileWhenStageRemovalFails(t *testing.T) {
	skipIfRoot(t)
	cacheDir := newStagingCacheDir(t)
	parent := filepath.Dir(cacheDir)
	owner := filepath.Join(parent, "v1.tmp-stuck.lock")
	stage := filepath.Join(parent, "v1.tmp-stuck")
	sealed := filepath.Join(stage, "sealed")
	mustWriteEmpty(t, owner)
	mustMkdir(t, sealed)
	mustWriteEmpty(t, filepath.Join(sealed, "file"))
	if err := os.Chmod(sealed, 0o500); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(sealed, 0o700) })

	if err := reclaimCacheStages(cacheDir); !errors.Is(err, os.ErrPermission) {
		t.Fatalf("reclaim with unremovable stage: got %v, want permission error", err)
	}
	// The registration must survive so a later call retries the cleanup.
	mustExist(t, owner)
	mustExist(t, filepath.Join(sealed, "file"))

	if err := os.Chmod(sealed, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := reclaimCacheStages(cacheDir); err != nil {
		t.Fatalf("retry after permissions restored: %v", err)
	}
	mustNotExist(t, stage)
	mustNotExist(t, owner)
}

func TestPrepareCacheStageCreatesLockedPrivateStage(t *testing.T) {
	cacheDir := newStagingCacheDir(t)
	stage, owner, err := prepareCacheStage(newTestFS(), cacheDir, "v1")
	if err != nil {
		t.Fatalf("prepare: %v", err)
	}
	t.Cleanup(func() { _ = owner.Close() })

	if !strings.HasPrefix(stage, cacheDir+".tmp-") {
		t.Fatalf("stage %q is not named after %q", stage, cacheDir)
	}
	if owner.Name() != stage+".lock" {
		t.Fatalf("owner file = %q, want %q", owner.Name(), stage+".lock")
	}
	info, err := os.Stat(stage)
	if err != nil {
		t.Fatal(err)
	}
	if !info.IsDir() || info.Mode().Perm() != 0o700 {
		t.Fatalf("stage mode = %v, want private directory", info.Mode())
	}

	// While the returned owner is open, reclamation must leave the stage alone.
	if err := reclaimCacheStages(cacheDir); err != nil {
		t.Fatalf("reclaim with live owner: %v", err)
	}
	mustExist(t, stage)
	mustExist(t, owner.Name())

	// Once the owner goes away, the next reclamation removes both.
	if err := owner.Close(); err != nil {
		t.Fatal(err)
	}
	if err := reclaimCacheStages(cacheDir); err != nil {
		t.Fatalf("reclaim after owner closed: %v", err)
	}
	mustNotExist(t, stage)
	mustNotExist(t, stage+".lock")
}

func TestPrepareCacheStageSkipsVerifiedCache(t *testing.T) {
	src := newTestFS()
	base := t.TempDir()
	cacheDir, err := Ensure(src, base, "v1")
	if err != nil {
		t.Fatal(err)
	}
	stage, owner, err := prepareCacheStage(src, cacheDir, "v1")
	if err != nil {
		t.Fatalf("prepare over verified cache: %v", err)
	}
	if stage != "" || owner != nil {
		if owner != nil {
			_ = owner.Close()
		}
		t.Fatalf("prepare over verified cache = (%q, %v), want no stage", stage, owner)
	}
	leftovers, err := filepath.Glob(cacheDir + ".tmp-*")
	if err != nil {
		t.Fatal(err)
	}
	if len(leftovers) != 0 {
		t.Fatalf("verified cache left stages or ownership files behind: %v", leftovers)
	}
}

func TestPrepareCacheStageRejectsUnsafeParent(t *testing.T) {
	t.Run("missing", func(t *testing.T) {
		cacheDir := filepath.Join(t.TempDir(), "missing", "v1")
		_, _, err := prepareCacheStage(newTestFS(), cacheDir, "v1")
		if err == nil || !strings.Contains(err.Error(), "engine: lock cache staging") || !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("missing parent: got %v", err)
		}
	})
	t.Run("world writable", func(t *testing.T) {
		cacheDir := newStagingCacheDir(t)
		if err := os.Chmod(filepath.Dir(cacheDir), 0o777); err != nil {
			t.Fatal(err)
		}
		_, _, err := prepareCacheStage(newTestFS(), cacheDir, "v1")
		if err == nil || !strings.Contains(err.Error(), "engine: lock cache staging") {
			t.Fatalf("world-writable parent: got %v", err)
		}
		if _, statErr := os.Lstat(cacheDir + ".lock"); !errors.Is(statErr, os.ErrNotExist) {
			t.Fatalf("unsafe parent got a publication lock file: %v", statErr)
		}
	})
}

func TestPrepareCacheStageReportsReclaimFailure(t *testing.T) {
	skipIfRoot(t)
	cacheDir := newStagingCacheDir(t)
	owner := filepath.Join(filepath.Dir(cacheDir), "v1.tmp-locked-out.lock")
	mustWriteEmpty(t, owner)
	if err := os.Chmod(owner, 0); err != nil {
		t.Fatal(err)
	}
	_, _, err := prepareCacheStage(newTestFS(), cacheDir, "v1")
	if err == nil || !strings.Contains(err.Error(), "engine: reclaim cache staging") || !errors.Is(err, os.ErrPermission) {
		t.Fatalf("reclaim failure: got %v", err)
	}
}

func TestPrepareCacheStageReportsOwnershipFileFailure(t *testing.T) {
	skipIfRoot(t)
	cacheDir := newStagingCacheDir(t)
	parent := filepath.Dir(cacheDir)
	// The publication lock file already exists, so only the ownership file
	// needs a new directory entry.
	mustWriteEmpty(t, cacheDir+".lock")
	if err := os.Chmod(parent, 0o500); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(parent, 0o700) })

	_, _, err := prepareCacheStage(newTestFS(), cacheDir, "v1")
	if err == nil || !strings.Contains(err.Error(), "engine: create staging ownership file") {
		t.Fatalf("read-only parent: got %v", err)
	}
	entries, readErr := os.ReadDir(parent)
	if readErr != nil {
		t.Fatal(readErr)
	}
	for _, entry := range entries {
		if strings.Contains(entry.Name(), ".tmp-") {
			t.Fatalf("failed prepare left %s behind", entry.Name())
		}
	}
}
