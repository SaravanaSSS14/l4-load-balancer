package main

import "testing"

func TestLRU(t *testing.T) {
	c := newLRU(2)
	if c.touch("a") || c.touch("b") {
		t.Fatal("empty cache reported a hit")
	}
	if !c.touch("a") {
		t.Fatal("a should be cached")
	}
	c.touch("c") // evicts b, the least recently used
	if c.touch("b") {
		t.Fatal("b should have been evicted")
	}
	if !c.touch("c") {
		t.Fatal("c should be cached")
	}
}
