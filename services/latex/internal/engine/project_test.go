package engine

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestValidatePath(t *testing.T) {
	tests := []struct {
		name string
		path string
		ok   bool
	}{
		{"entry point", "main.tex", true},
		{"nested", "chapters/intro.tex", true},
		{"hidden file", ".latexmkrc", true},
		{"unicode", "figures/übersicht.pdf", true},
		{"empty", "", false},
		{"parent traversal", "../secret.tex", false},
		{"inner traversal", "chapters/../../secret.tex", false},
		{"absolute", "/etc/passwd", false},
		{"current directory", "./main.tex", false},
		{"double slash", "chapters//intro.tex", false},
		{"trailing slash", "chapters/", false},
		{"backslash", `chapters\intro.tex`, false},
		{"nul byte", "main.tex\x00.png", false},
		{"newline", "main\n.tex", false},
		{"invalid utf8", "main\xff.tex", false},
		{"too long", strings.Repeat("a", 513), false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			err := ValidatePath(tt.path, 512)
			if (err == nil) != tt.ok {
				t.Fatalf("ValidatePath(%q) error = %v, want ok=%v", tt.path, err, tt.ok)
			}
			var projectErr *ProjectError
			if err != nil && !errors.As(err, &projectErr) {
				t.Fatalf("ValidatePath(%q) error %T is not a *ProjectError", tt.path, err)
			}
		})
	}
}

func TestValidateProject(t *testing.T) {
	limits := Limits{MaxFiles: 3, MaxTotalBytes: 10, MaxPathBytes: 64}
	main := File{Path: "main.tex", Data: []byte("x")}
	tests := []struct {
		name    string
		files   []File
		wantErr string
	}{
		{"minimal", []File{main}, ""},
		{"nested files", []File{main, {Path: "a/b.tex"}, {Path: "a/c.tex"}}, ""},
		{"no entry point", []File{{Path: "other.tex"}}, "no main.tex"},
		{"no files", nil, "no main.tex"},
		{"too many files", []File{main, {Path: "a"}, {Path: "b"}, {Path: "c"}}, "4 files"},
		{"too large", []File{main, {Path: "big.bin", Data: make([]byte, 10)}}, "larger than 10 bytes"},
		{"duplicate", []File{main, {Path: "main.tex"}}, "more than once"},
		{"file used as directory", []File{main, {Path: "fig"}, {Path: "fig/a.png"}}, "also used as a directory"},
		{"traversal", []File{main, {Path: "../escape.tex"}}, "not a clean relative path"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			err := ValidateProject(tt.files, limits)
			if tt.wantErr == "" {
				if err != nil {
					t.Fatalf("unexpected error: %v", err)
				}
				return
			}
			if err == nil || !strings.Contains(err.Error(), tt.wantErr) {
				t.Fatalf("error = %v, want it to contain %q", err, tt.wantErr)
			}
		})
	}
}

func TestMaterializeWritesPrivateFiles(t *testing.T) {
	dir := t.TempDir()
	files := []File{
		{Path: "main.tex", Data: []byte(`\input{chapters/intro}`)},
		{Path: "chapters/intro.tex", Data: []byte("Intro")},
		{Path: "figures/plot.png", Data: []byte{0x89, 'P', 'N', 'G'}},
	}
	if err := Materialize(dir, files); err != nil {
		t.Fatal(err)
	}
	for _, file := range files {
		target := filepath.Join(dir, file.Path)
		data, err := os.ReadFile(target)
		if err != nil {
			t.Fatal(err)
		}
		if string(data) != string(file.Data) {
			t.Errorf("%s = %q, want %q", file.Path, data, file.Data)
		}
		info, err := os.Stat(target)
		if err != nil {
			t.Fatal(err)
		}
		if mode := info.Mode().Perm(); mode != 0o600 {
			t.Errorf("%s mode = %o, want 600", file.Path, mode)
		}
	}
}

func TestMaterializeCannotEscapeEvenWithoutValidation(t *testing.T) {
	parent := t.TempDir()
	dir := filepath.Join(parent, "project")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"../escape.tex", "/escape.tex"} {
		if err := Materialize(dir, []File{{Path: name, Data: []byte("x")}}); err == nil {
			t.Errorf("Materialize(%q) succeeded, want an error", name)
		}
	}
	if _, err := os.Stat(filepath.Join(parent, "escape.tex")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a file escaped the project directory: %v", err)
	}
}

func TestScratchDirIsPrivateAndUnique(t *testing.T) {
	parent := t.TempDir()
	first, err := scratchDir(parent, "compile-")
	if err != nil {
		t.Fatal(err)
	}
	second, err := scratchDir(parent, "compile-")
	if err != nil {
		t.Fatal(err)
	}
	if first == second {
		t.Fatal("scratch directories are not unique")
	}
	info, err := os.Stat(first)
	if err != nil {
		t.Fatal(err)
	}
	if mode := info.Mode().Perm(); mode != 0o700 {
		t.Fatalf("scratch directory mode = %o, want 700", mode)
	}
	if name := filepath.Base(first); len(name) < len("compile-")+26 {
		t.Fatalf("scratch directory name %q has too little randomness", name)
	}
}
