// Package engine materializes LaTeX projects in private scratch directories and
// runs the Tectonic engine and the SyncTeX utility on them.
package engine

import (
	"crypto/rand"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"strings"
	"unicode"
	"unicode/utf8"
)

// EntryPoint is the project file the engine compiles.
const EntryPoint = "main.tex"

// Limits bounds the projects accepted for compilation.
type Limits struct {
	MaxFiles      int
	MaxTotalBytes int64
	MaxPathBytes  int
}

// DefaultLimits returns the service limits. The total size keeps a
// base64-encoded project below the 160 MiB request body limit.
func DefaultLimits() Limits {
	return Limits{MaxFiles: 1000, MaxTotalBytes: 100 << 20, MaxPathBytes: 512}
}

// File is one project file addressed by a slash-separated relative path.
type File struct {
	Path string
	Data []byte
}

// ProjectError reports why a project or a source path was rejected.
type ProjectError struct {
	Reason string
}

func (e *ProjectError) Error() string {
	return "invalid project: " + e.Reason
}

func projectErrorf(format string, args ...any) error {
	return &ProjectError{Reason: fmt.Sprintf(format, args...)}
}

// ValidatePath accepts only clean, relative, slash-separated paths without
// control characters, so a project file can never leave its directory.
func ValidatePath(name string, maxBytes int) error {
	switch {
	case name == "":
		return projectErrorf("a file path is empty")
	case len(name) > maxBytes:
		return projectErrorf("a file path is longer than %d bytes", maxBytes)
	case !utf8.ValidString(name):
		return projectErrorf("a file path is not valid UTF-8")
	case strings.ContainsFunc(name, unicode.IsControl):
		return projectErrorf("file path %q contains a control character", name)
	case strings.Contains(name, `\`):
		return projectErrorf("file path %q contains a backslash", name)
	case path.IsAbs(name):
		return projectErrorf("file path %q is absolute", name)
	}
	for segment := range strings.SplitSeq(name, "/") {
		if segment == "" || segment == "." || segment == ".." {
			return projectErrorf("file path %q is not a clean relative path", name)
		}
	}
	return nil
}

// ValidateProject checks paths, limits and the directory structure of a
// project without touching the file system.
func ValidateProject(files []File, limits Limits) error {
	if len(files) > limits.MaxFiles {
		return projectErrorf("the project has %d files; the limit is %d", len(files), limits.MaxFiles)
	}
	paths := make(map[string]struct{}, len(files))
	var total int64
	for _, file := range files {
		if err := ValidatePath(file.Path, limits.MaxPathBytes); err != nil {
			return err
		}
		if _, duplicate := paths[file.Path]; duplicate {
			return projectErrorf("file path %q occurs more than once", file.Path)
		}
		paths[file.Path] = struct{}{}
		total += int64(len(file.Data))
		if total > limits.MaxTotalBytes {
			return projectErrorf("the project is larger than %d bytes", limits.MaxTotalBytes)
		}
	}
	for name := range paths {
		for dir := path.Dir(name); dir != "."; dir = path.Dir(dir) {
			if _, conflict := paths[dir]; conflict {
				return projectErrorf("file path %q is also used as a directory", dir)
			}
		}
	}
	if _, ok := paths[EntryPoint]; !ok {
		return projectErrorf("the project has no %s", EntryPoint)
	}
	return nil
}

// Materialize writes files below dir. Every path is resolved through os.Root,
// so no file can be created outside dir even if validation was skipped.
func Materialize(dir string, files []File) error {
	root, err := os.OpenRoot(dir)
	if err != nil {
		return err
	}
	defer root.Close()
	for _, file := range files {
		if parent := path.Dir(file.Path); parent != "." {
			if err := root.MkdirAll(parent, 0o700); err != nil {
				return err
			}
		}
		if err := createFile(root, file.Path, file.Data); err != nil {
			return err
		}
	}
	return nil
}

func createFile(root *os.Root, name string, data []byte) error {
	handle, err := root.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return err
	}
	if _, err := handle.Write(data); err != nil {
		handle.Close()
		return err
	}
	return handle.Close()
}

// scratchDir creates a private directory with an unguessable name below
// parent and returns its canonical path. Concurrent compilations run as the
// same user, so the random name keeps one project out of reach of another.
func scratchDir(parent, prefix string) (string, error) {
	if parent == "" {
		parent = os.TempDir()
	}
	dir := filepath.Join(parent, prefix+strings.ToLower(rand.Text()))
	if err := os.Mkdir(dir, 0o700); err != nil {
		return "", err
	}
	canonical, err := filepath.EvalSymlinks(dir)
	if err != nil {
		os.RemoveAll(dir)
		return "", err
	}
	return canonical, nil
}
