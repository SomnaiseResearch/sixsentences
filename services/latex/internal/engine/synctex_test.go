package engine

import (
	"bytes"
	"compress/gzip"
	"context"
	"errors"
	"path/filepath"
	"testing"
)

func gzipText(t *testing.T, text string) []byte {
	t.Helper()
	var out bytes.Buffer
	writer := gzip.NewWriter(&out)
	if _, err := writer.Write([]byte(text)); err != nil {
		t.Fatal(err)
	}
	if err := writer.Close(); err != nil {
		t.Fatal(err)
	}
	return out.Bytes()
}

func TestNormalizeSynctex(t *testing.T) {
	root := "/tmp/compile-abc"
	tests := []struct {
		name  string
		input string
		want  string
	}{
		{
			name:  "strips the compile directory",
			input: "Input:1:/tmp/compile-abc/main.tex\nInput:2:/tmp/compile-abc/chapters/intro.tex\n",
			want:  "Input:1:main.tex\nInput:2:chapters/intro.tex\n",
		},
		{
			name:  "keeps unrelated absolute paths",
			input: "Input:3:/usr/share/texmf/article.cls\nInput:4:/tmp/compile-abcdef/other.tex\n",
			want:  "Input:3:/usr/share/texmf/article.cls\nInput:4:/tmp/compile-abcdef/other.tex\n",
		},
		{
			name:  "keeps non-UTF-8 bytes",
			input: "Input:5:/tmp/compile-abc/caf\xe9.tex\n",
			want:  "Input:5:caf\xe9.tex\n",
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			normalized, err := NormalizeSynctex(gzipText(t, tt.input), root)
			if err != nil {
				t.Fatal(err)
			}
			if got := gunzip(t, normalized); got != tt.want {
				t.Fatalf("got %q, want %q", got, tt.want)
			}
		})
	}
	if _, err := NormalizeSynctex([]byte("not gzip"), root); err == nil {
		t.Fatal("invalid gzip data was accepted")
	}
}

func TestSynctexFields(t *testing.T) {
	output := "This is SyncTeX command line utility\r\nSyncTeX result begin\nOutput:/tmp/main.pdf\nPage:2\nPage:9\nx:72.5\nUnknown:1\nInput: chapters/a.tex \nSyncTeX result end\n"
	fields := synctexFields(output)
	want := map[string]string{"Output": "/tmp/main.pdf", "Page": "2", "x": "72.5", "Input": "chapters/a.tex"}
	if len(fields) != len(want) {
		t.Fatalf("fields = %v, want %v", fields, want)
	}
	for key, value := range want {
		if fields[key] != value {
			t.Errorf("fields[%q] = %q, want %q", key, fields[key], value)
		}
	}
}

func syncEngine(t *testing.T, synctexScript string) *Engine {
	t.Helper()
	engine := testEngine(t, "exit 0\n")
	engine.Synctex = writeScript(t, synctexScript)
	return engine
}

var document = Document{PDF: []byte("%PDF-1.4"), Synctex: []byte("sync")}

func TestSynctexForward(t *testing.T) {
	tests := []struct {
		name   string
		script string
		source string
		line   int
		column int
		want   *ForwardResult
	}{
		{
			name: "first rectangle",
			script: `test "$1" = view && test "$2" = -i && test "$3" = 3:2:chapters/intro.tex || exit 9
test -f chapters/intro.tex && test -f main.pdf && test -f main.synctex.gz || exit 8
printf 'SyncTeX result begin\nOutput:%s\nPage:2\nx:72.5\ny:100\nh:70\nv:98\nW:300.25\nH:12\nPage:5\nSyncTeX result end\n' "$5"
`,
			source: "chapters/intro.tex", line: 3, column: 2,
			want: &ForwardResult{Page: 2, X: 72.5, Y: 100, Width: 300.25, Height: 12},
		},
		{
			name:   "clamps line and column like the API",
			script: "test \"$3\" = 1:1:main.tex || exit 9\nprintf 'Page:1\\n'\n",
			source: "main.tex", line: -4, column: 0,
			want: &ForwardResult{Page: 1},
		},
		{
			name:   "no mapping",
			script: "exit 1\n",
			source: "main.tex", line: 1, column: 1,
		},
		{
			name:   "no page in the output",
			script: "printf 'SyncTeX result begin\\nSyncTeX result end\\n'\n",
			source: "main.tex", line: 1, column: 1,
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			engine := syncEngine(t, tt.script)
			got, err := engine.SynctexForward(context.Background(), document, tt.source, tt.line, tt.column)
			if err != nil {
				t.Fatal(err)
			}
			if (got == nil) != (tt.want == nil) || got != nil && *got != *tt.want {
				t.Fatalf("got %+v, want %+v", got, tt.want)
			}
		})
	}
}

func TestSynctexForwardRejectsUnsafeSourcePaths(t *testing.T) {
	engine := syncEngine(t, "printf 'Page:1\\n'\n")
	for _, source := range []string{"../escape.tex", "/etc/passwd", "a//b.tex", "main.pdf/inner.tex"} {
		_, err := engine.SynctexForward(context.Background(), document, source, 1, 1)
		var projectErr *ProjectError
		if !errors.As(err, &projectErr) {
			t.Errorf("SynctexForward(%q) error = %v, want a *ProjectError", source, err)
		}
	}
}

func TestSynctexInverse(t *testing.T) {
	tests := []struct {
		name   string
		script string
		page   int
		x, y   float64
		want   *InverseResult
	}{
		{
			name: "main file is reported by name",
			script: `test "$1" = edit && test "$2" = -o || exit 9
case "$3" in 2:72.5:100:*/main.pdf) ;; *) exit 8 ;; esac
printf 'Input:%s/main.tex\nLine:12\nColumn:-1\n' "$(pwd -P)"
`,
			page: 2, x: 72.5, y: 100,
			want: &InverseResult{Path: "main.tex", Line: 12, Column: -1},
		},
		{
			name:   "nested files keep their relative path",
			script: "printf 'Input:./chapters/intro.tex\\nLine:4\\n'\n",
			page:   1, x: 1, y: 1,
			want: &InverseResult{Path: "./chapters/intro.tex", Line: 4},
		},
		{
			name:   "backslashes become slashes",
			script: "printf 'Input:chapters\\\\intro.tex\\nLine:4\\nColumn:3\\n'\n",
			page:   1, x: 1, y: 1,
			want: &InverseResult{Path: "chapters/intro.tex", Line: 4, Column: 3},
		},
		{
			name:   "page is clamped",
			script: "case \"$3\" in 1:0:0:*) printf 'Input:main.tex\\nLine:1\\n' ;; *) exit 9 ;; esac\n",
			page:   0, x: 0, y: 0,
			want: &InverseResult{Path: "main.tex", Line: 1},
		},
		{
			name:   "no line in the output",
			script: "printf 'Input:main.tex\\n'\n",
			page:   1, x: 1, y: 1,
		},
		{
			name:   "no mapping",
			script: "exit 1\n",
			page:   1, x: 1, y: 1,
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			engine := syncEngine(t, tt.script)
			got, err := engine.SynctexInverse(context.Background(), document, tt.page, tt.x, tt.y)
			if err != nil {
				t.Fatal(err)
			}
			if (got == nil) != (tt.want == nil) || got != nil && *got != *tt.want {
				t.Fatalf("got %+v, want %+v", got, tt.want)
			}
		})
	}
}

func TestSynctexMissingUtility(t *testing.T) {
	engine := syncEngine(t, "exit 0\n")
	engine.Synctex = filepath.Join(t.TempDir(), "synctex")
	if _, err := engine.SynctexForward(context.Background(), document, "main.tex", 1, 1); !errors.Is(err, ErrSynctexMissing) {
		t.Fatalf("forward error = %v, want ErrSynctexMissing", err)
	}
	if _, err := engine.SynctexInverse(context.Background(), document, 1, 1, 1); !errors.Is(err, ErrSynctexMissing) {
		t.Fatalf("inverse error = %v, want ErrSynctexMissing", err)
	}
}
