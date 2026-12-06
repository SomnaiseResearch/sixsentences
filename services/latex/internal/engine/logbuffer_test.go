package engine

import (
	"strings"
	"testing"
)

func TestLogBuffer(t *testing.T) {
	tests := []struct {
		name   string
		limit  int
		writes []string
		want   string
	}{
		{"empty", 8, nil, ""},
		{"within budget", 8, []string{"abc", "def"}, "abcdef"},
		{"exactly at budget", 8, []string{"abcdefgh"}, "abcdefgh"},
		{"keeps head and tail", 8, []string{"abcd", "efghij", "klmn"}, "abcd\n[... 6 bytes omitted ...]\nklmn"},
		{"many small writes", 4, strings.Split("abcdefghij", ""), "ab\n[... 6 bytes omitted ...]\nij"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			buffer := newLogBuffer(tt.limit)
			for _, chunk := range tt.writes {
				n, err := buffer.Write([]byte(chunk))
				if err != nil || n != len(chunk) {
					t.Fatalf("Write(%q) = %d, %v", chunk, n, err)
				}
			}
			if got := buffer.String(); got != tt.want {
				t.Fatalf("String() = %q, want %q", got, tt.want)
			}
		})
	}
}

func TestLogBufferMemoryStaysBounded(t *testing.T) {
	buffer := newLogBuffer(64)
	chunk := []byte(strings.Repeat("x", 1000))
	for range 1000 {
		buffer.Write(chunk)
	}
	if size := cap(buffer.head) + cap(buffer.tail); size > 4096 {
		t.Fatalf("buffer retains %d bytes after 1 MB of input", size)
	}
	if !strings.Contains(buffer.String(), "bytes omitted") {
		t.Fatal("truncation is not reported")
	}
}
