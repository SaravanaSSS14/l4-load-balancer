package balancer

import (
	"fmt"
	"testing"
)

func makePool(t *testing.T, policy string, n int) *Pool {
	t.Helper()
	var bs []*Backend
	for i := 1; i <= n; i++ {
		bs = append(bs, &Backend{ID: fmt.Sprintf("backend-%d", i)})
	}
	p, err := New(policy, 100, 0.25)
	if err != nil {
		t.Fatal(err)
	}
	return NewPool(bs, p)
}

func clients(n int) []string {
	var ips []string
	for i := 0; i < n; i++ {
		ips = append(ips, fmt.Sprintf("10.10.%d.%d", 1+i/250, 1+i%250))
	}
	return ips
}

func TestRoundRobinIsEven(t *testing.T) {
	p := makePool(t, "roundrobin", 5)
	count := map[string]int{}
	for i := 0; i < 1000; i++ {
		count[p.Pick("10.10.1.1").ID]++
	}
	for id, c := range count {
		if c != 200 {
			t.Fatalf("%s got %d, want 200", id, c)
		}
	}
}

func TestHashPoliciesAreSticky(t *testing.T) {
	for _, name := range []string{"hash", "consistent", "bounded"} {
		p := makePool(t, name, 5)
		for _, ip := range clients(100) {
			first := p.Pick(ip)
			for i := 0; i < 5; i++ {
				if p.Pick(ip) != first {
					t.Fatalf("%s: %s moved between picks", name, ip)
				}
			}
		}
	}
}

// Removing one of five backends should move about 1/5 of clients under
// consistent hashing and about 4/5 under mod-N hashing.
func TestRemapOnRemoval(t *testing.T) {
	ips := clients(2000)
	moved := func(name string) float64 {
		p := makePool(t, name, 5)
		before := map[string]string{}
		for _, ip := range ips {
			before[ip] = p.Pick(ip).ID
		}
		p.SetUp(p.Backends()[2], false)
		n := 0
		for _, ip := range ips {
			if p.Pick(ip).ID != before[ip] {
				n++
			}
		}
		return float64(n) / float64(len(ips))
	}

	if f := moved("consistent"); f < 0.12 || f > 0.30 {
		t.Fatalf("consistent moved %.2f of clients, want about 0.2", f)
	}
	if f := moved("hash"); f < 0.70 {
		t.Fatalf("mod hash moved only %.2f of clients, want about 0.8", f)
	}
}

func TestLeastLoadedPicksIdleBackend(t *testing.T) {
	p := makePool(t, "leastloaded", 3)
	bs := p.Backends()
	bs[0].Acquire()
	bs[0].Acquire()
	bs[2].Acquire()
	if got := p.Pick(""); got != bs[1] {
		t.Fatalf("picked %s, want %s", got.ID, bs[1].ID)
	}
}

func TestDownBackendIsNeverPicked(t *testing.T) {
	for _, name := range []string{"roundrobin", "hash", "leastloaded", "consistent", "bounded"} {
		p := makePool(t, name, 4)
		dead := p.Backends()[1]
		p.SetUp(dead, false)
		for _, ip := range clients(500) {
			if p.Pick(ip) == dead {
				t.Fatalf("%s picked a backend that is down", name)
			}
		}
		p.SetUp(p.Backends()[0], false)
		p.SetUp(p.Backends()[2], false)
		p.SetUp(p.Backends()[3], false)
		if p.Pick("10.10.1.1") != nil {
			t.Fatalf("%s returned a backend with none up", name)
		}
	}
}

// With no load, bounded behaves exactly like plain consistent hashing. Once a
// client's home backend is over the limit, the client goes somewhere else.
func TestBoundedSpillsOverWhenFull(t *testing.T) {
	plain := makePool(t, "consistent", 5)
	p := makePool(t, "bounded", 5)
	ips := clients(200)
	for _, ip := range ips {
		if plain.Pick(ip).ID != p.Pick(ip).ID {
			t.Fatalf("idle pool: bounded and consistent disagree for %s", ip)
		}
	}

	home := p.Pick(ips[0])
	for i := 0; i < 10; i++ {
		home.Acquire()
	}
	// 10 open connections on one backend, average 2, limit ceil(1.25*11/5) = 3.
	if got := p.Pick(ips[0]); got == home {
		t.Fatalf("%s is over the limit but was still picked", home.ID)
	}
}
