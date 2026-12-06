package engine

import (
	"fmt"
	"sync"
)

// logBuffer is an io.Writer that keeps the beginning and the end of a stream
// within a fixed memory budget, so a runaway engine cannot exhaust memory.
type logBuffer struct {
	mu    sync.Mutex
	half  int
	head  []byte
	tail  []byte
	total int64
}

func newLogBuffer(limit int) *logBuffer {
	return &logBuffer{half: max(limit/2, 1)}
}

func (b *logBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	written := len(p)
	b.total += int64(written)
	if room := b.half - len(b.head); room > 0 {
		take := min(room, len(p))
		b.head = append(b.head, p[:take]...)
		p = p[take:]
	}
	if len(p) > 0 {
		b.tail = append(b.tail, p...)
		if len(b.tail) > 2*b.half {
			b.tail = append(b.tail[:0], b.tail[len(b.tail)-b.half:]...)
		}
	}
	return written, nil
}

func (b *logBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	tail := b.tail
	if len(tail) > b.half {
		tail = tail[len(tail)-b.half:]
	}
	omitted := b.total - int64(len(b.head)) - int64(len(tail))
	if omitted <= 0 {
		return string(b.head) + string(tail)
	}
	return fmt.Sprintf("%s\n[... %d bytes omitted ...]\n%s", b.head, omitted, tail)
}
