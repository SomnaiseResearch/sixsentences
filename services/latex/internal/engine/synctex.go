package engine

import (
	"bytes"
	"compress/gzip"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

const (
	synctexTimeout     = 10 * time.Second
	maxSynctexOutput   = 1 << 20
	maxSynctexInflated = 512 << 20
)

// ErrSynctexMissing is returned when the SyncTeX utility is not installed.
var ErrSynctexMissing = errors.New("the SyncTeX utility is not installed")

var synctexKeys = map[string]bool{
	"Output": true, "Page": true, "Input": true, "Line": true, "Column": true,
	"x": true, "y": true, "h": true, "v": true, "W": true, "H": true,
}

// Document is a compiled PDF with the gzip-compressed SyncTeX data from the
// same compilation.
type Document struct {
	PDF     []byte
	Synctex []byte
}

// ForwardResult is the first PDF rectangle rendered from a source location.
type ForwardResult struct {
	Page   int     `json:"page"`
	X      float64 `json:"x"`
	Y      float64 `json:"y"`
	Width  float64 `json:"width"`
	Height float64 `json:"height"`
}

// InverseResult is the source location rendered at a PDF coordinate.
type InverseResult struct {
	Path   string `json:"path"`
	Line   int    `json:"line"`
	Column int    `json:"column"`
}

// NormalizeSynctex removes the absolute compile directory from gzip-compressed
// SyncTeX data, so its input records name project-relative paths that a later
// lookup can resolve in any directory. root must be the canonical path the
// engine ran in.
func NormalizeSynctex(compressed []byte, root string) ([]byte, error) {
	reader, err := gzip.NewReader(bytes.NewReader(compressed))
	if err != nil {
		return nil, err
	}
	inflated, err := io.ReadAll(io.LimitReader(reader, maxSynctexInflated+1))
	if err != nil {
		return nil, err
	}
	if len(inflated) > maxSynctexInflated {
		return nil, errors.New("SyncTeX data exceeds the size limit")
	}
	inflated = bytes.ReplaceAll(inflated, []byte(root+"/"), nil)
	var out bytes.Buffer
	writer := gzip.NewWriter(&out)
	if _, err := writer.Write(inflated); err != nil {
		return nil, err
	}
	if err := writer.Close(); err != nil {
		return nil, err
	}
	return out.Bytes(), nil
}

// SynctexForward maps a source line and column to the first matching PDF
// rectangle. It returns nil when the utility finds no mapping.
func (e *Engine) SynctexForward(ctx context.Context, doc Document, source string, line, column int) (*ForwardResult, error) {
	if err := ValidatePath(source, DefaultLimits().MaxPathBytes); err != nil {
		return nil, err
	}
	var result *ForwardResult
	err := e.withDocument(doc, func(dir string, root *os.Root) error {
		if err := touch(root, source); err != nil {
			return projectErrorf("source path %q conflicts with the compiled document", source)
		}
		input := fmt.Sprintf("%d:%d:%s", max(line, 1), max(column, 1), source)
		fields, err := e.query(ctx, dir, "view", "-i", input, "-o", filepath.Join(dir, "main.pdf"), "-d", dir)
		if err != nil || fields == nil {
			return err
		}
		result = forwardResult(fields)
		return nil
	})
	return result, err
}

// SynctexInverse maps a PDF coordinate in big points back to a project source
// location. It returns nil when the utility finds no mapping.
func (e *Engine) SynctexInverse(ctx context.Context, doc Document, page int, x, y float64) (*InverseResult, error) {
	var result *InverseResult
	err := e.withDocument(doc, func(dir string, _ *os.Root) error {
		output := fmt.Sprintf("%d:%s:%s:%s", max(page, 1), formatPoint(x), formatPoint(y), filepath.Join(dir, "main.pdf"))
		fields, err := e.query(ctx, dir, "edit", "-o", output, "-d", dir)
		if err != nil || fields == nil {
			return err
		}
		result = inverseResult(fields)
		return nil
	})
	return result, err
}

func (e *Engine) withDocument(doc Document, use func(dir string, root *os.Root) error) error {
	dir, err := scratchDir(e.WorkDir, "sync-")
	if err != nil {
		return fmt.Errorf("create scratch directory: %w", err)
	}
	defer os.RemoveAll(dir)
	root, err := os.OpenRoot(dir)
	if err != nil {
		return err
	}
	defer root.Close()
	if err := root.WriteFile("main.pdf", doc.PDF, 0o600); err != nil {
		return err
	}
	if err := root.WriteFile("main.synctex.gz", doc.Synctex, 0o600); err != nil {
		return err
	}
	return use(dir, root)
}

// query runs the SyncTeX utility and returns its recognized output fields, or
// nil when it exits unsuccessfully.
func (e *Engine) query(ctx context.Context, dir string, args ...string) (map[string]string, error) {
	ctx, cancel := context.WithTimeout(ctx, synctexTimeout)
	defer cancel()
	cmd := exec.Command(e.Synctex, args...)
	cmd.Dir = dir
	cmd.Env = e.environment()
	stdout := newLogBuffer(maxSynctexOutput)
	cmd.Stdout = stdout
	stopped, err := runGroup(ctx, cmd, e.killGrace())
	switch {
	case isMissingExecutable(err):
		return nil, ErrSynctexMissing
	case stopped:
		return nil, fmt.Errorf("SyncTeX utility stopped: %w", context.Cause(ctx))
	case cmd.ProcessState == nil:
		return nil, fmt.Errorf("start SyncTeX utility: %w", err)
	case !cmd.ProcessState.Success():
		return nil, nil
	}
	return synctexFields(stdout.String()), nil
}

func touch(root *os.Root, name string) error {
	if parent := path.Dir(name); parent != "." {
		if err := root.MkdirAll(parent, 0o700); err != nil {
			return err
		}
	}
	handle, err := root.OpenFile(name, os.O_WRONLY|os.O_CREATE, 0o600)
	if err != nil {
		return err
	}
	return handle.Close()
}

func synctexFields(output string) map[string]string {
	fields := make(map[string]string)
	for line := range strings.SplitSeq(output, "\n") {
		key, value, found := strings.Cut(strings.TrimSuffix(line, "\r"), ":")
		if !found || !synctexKeys[key] {
			continue
		}
		if _, seen := fields[key]; !seen {
			fields[key] = strings.TrimSpace(value)
		}
	}
	return fields
}

func forwardResult(fields map[string]string) *ForwardResult {
	page, err := strconv.Atoi(fields["Page"])
	if err != nil {
		return nil
	}
	var values [4]float64
	for i, key := range []string{"x", "y", "W", "H"} {
		value, ok := fields[key]
		if !ok {
			continue
		}
		if values[i], err = strconv.ParseFloat(value, 64); err != nil {
			return nil
		}
	}
	return &ForwardResult{Page: page, X: values[0], Y: values[1], Width: values[2], Height: values[3]}
}

func inverseResult(fields map[string]string) *InverseResult {
	input, hasInput := fields["Input"]
	line, err := strconv.Atoi(fields["Line"])
	if !hasInput || err != nil {
		return nil
	}
	column := 0
	if value, ok := fields["Column"]; ok {
		if column, err = strconv.Atoi(value); err != nil {
			return nil
		}
	}
	input = strings.ReplaceAll(input, `\`, "/")
	if strings.HasSuffix(input, EntryPoint) {
		input = input[strings.LastIndex(input, "/")+1:]
	}
	return &InverseResult{Path: input, Line: line, Column: column}
}

func formatPoint(value float64) string {
	return strconv.FormatFloat(value, 'f', -1, 64)
}
