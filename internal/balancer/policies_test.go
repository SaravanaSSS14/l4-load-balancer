package balancer

import (
	"fmt"
	"testing"
	"time"
)

func makePool(t *testing.T, policy string, n int) *Pool {
	t.Helper()
	var bs []*Backend
	for i := 1; i <= n; i++ {
		bs = append(bs, &Backend{ID: fmt.Sprintf("backend-%d", i)})
	}
	p, err := New(policy, 100, 0.25, 10*time.Second)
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
	for _, name := range []string{"hash", "consistent", "bounded", "sticky", "maglev", "stickylat", "sticky2c", "stickydamp"} {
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
	for _, name := range []string{"roundrobin", "hash", "leastloaded", "p2c", "latency", "consistent", "bounded", "sticky", "sticky2c", "stickylat", "maglev", "sticky-nosmooth", "sticky-nomemory", "sticky-neither", "stickydamp"} {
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

// Sticky: same placement as consistent hashing on an idle pool; a short
// burst of open connections doesn't move anyone (Bounded would); sustained
// load does, and the client then stays on its new backend.
func TestStickyIgnoresBurstsButSpillsOnLoad(t *testing.T) {
	plain := makePool(t, "consistent", 5)
	p := makePool(t, "sticky", 5)
	ips := clients(200)
	for _, ip := range ips {
		if plain.Pick(ip).ID != p.Pick(ip).ID {
			t.Fatalf("idle pool: sticky and consistent disagree for %s", ip)
		}
	}

	home := p.Pick(ips[0])
	for i := 0; i < 3; i++ {
		home.Acquire() // a burst, but the smoothed load is still 0
	}
	if got := p.Pick(ips[0]); got != home {
		t.Fatalf("moved %s on a momentary burst", ips[0])
	}

	home.setLoad(10) // sustained: average 2, limit 1.25*2+1 = 3.5
	moved := p.Pick(ips[0])
	if moved == home {
		t.Fatalf("%s is over the limit but was still picked", home.ID)
	}
	home.setLoad(0)
	if p.Pick(ips[0]) != moved {
		t.Fatalf("client went straight back home instead of staying on its warm backend")
	}
}

// When a backend comes back, its old clients don't all move back at once.
func TestStickyNoMoveBackOnRecovery(t *testing.T) {
	p := makePool(t, "sticky", 5)
	ips := clients(500)
	victim := p.Backends()[2]
	p.SetUp(victim, false)
	before := map[string]*Backend{}
	for _, ip := range ips {
		before[ip] = p.Pick(ip)
	}
	p.SetUp(victim, true)
	for _, ip := range ips {
		if p.Pick(ip) != before[ip] {
			t.Fatalf("%s moved when %s came back", ip, victim.ID)
		}
	}
}

// The ablation variants: without memory a recovered backend takes its
// clients straight back; without smoothing a momentary burst moves a client.
func TestStickyAblationVariants(t *testing.T) {
	p := makePool(t, "sticky-nomemory", 5)
	ips := clients(500)
	victim := p.Backends()[2]
	p.SetUp(victim, false)
	p.SetUp(victim, true)
	back := 0
	for _, ip := range ips {
		if p.Pick(ip) == victim {
			back++
		}
	}
	if back == 0 {
		t.Fatal("sticky-nomemory should send the ring's clients back to a recovered backend")
	}

	q := makePool(t, "sticky-nosmooth", 5)
	home := q.Pick(ips[0])
	for i := 0; i < 3; i++ {
		home.Acquire() // instantaneous count 3 > limit 1.25*3/5+1 = 1.75
	}
	if q.Pick(ips[0]) == home {
		t.Fatal("sticky-nosmooth should react to the instantaneous count")
	}
}

// With two backends, P2C always sees both, so it must pick the idle one; with
// many, it spreads connections roughly evenly.
func TestTwoChoices(t *testing.T) {
	p := makePool(t, "p2c", 2)
	busy := p.Backends()[0]
	busy.Acquire()
	for i := 0; i < 50; i++ {
		if p.Pick("") == busy {
			t.Fatal("p2c picked the busier of two backends")
		}
	}
	q := makePool(t, "p2c", 5)
	count := map[string]int{}
	for i := 0; i < 5000; i++ {
		count[q.Pick("").ID]++
	}
	for id, c := range count {
		if c < 700 || c > 1300 {
			t.Fatalf("%s got %d of 5000", id, c)
		}
	}
}

// sticky2c: on an idle pool it is plain consistent hashing; when a home
// backend is overloaded, its clients don't all pile onto the same neighbour.
func TestSticky2CSpreadsSpills(t *testing.T) {
	plain := makePool(t, "consistent", 5)
	p := makePool(t, "sticky2c", 5)
	ips := clients(400)
	for _, ip := range ips {
		if plain.Pick(ip).ID != p.Pick(ip).ID {
			t.Fatalf("idle pool: sticky2c and consistent disagree for %s", ip)
		}
	}
	q := makePool(t, "sticky2c", 5)
	hot := q.Backends()[0]
	hot.setLoad(50) // average 10, limit 1.25*10+1 = 13.5
	targets := map[string]int{}
	for _, ip := range ips {
		if plain.Pick(ip) == plain.Backends()[0] {
			targets[q.Pick(ip).ID]++
		}
	}
	if targets[hot.ID] > 0 {
		t.Fatal("a client stayed on the overloaded backend")
	}
	if len(targets) < 2 {
		t.Fatalf("all spilled clients went to one backend: %v", targets)
	}
}

func TestLatencyAvoidsSlowBackend(t *testing.T) {
	p := makePool(t, "latency", 2)
	slow, fast := p.Backends()[0], p.Backends()[1]
	slow.Observe(40 * time.Millisecond)
	fast.Observe(2 * time.Millisecond)
	for i := 0; i < 50; i++ {
		if p.Pick("") == slow {
			t.Fatal("latency policy picked the slow backend of two")
		}
	}
}

// Maglev: every backend owns almost exactly size/N slots, and removing one
// of five moves about a fifth of clients, like consistent hashing.
func TestMaglevBalanceAndDisruption(t *testing.T) {
	p := makePool(t, "maglev", 5)
	m := p.Policy().(*Maglev)
	owned := map[*Backend]int{}
	for _, b := range m.table {
		owned[b]++
	}
	for b, c := range owned {
		if d := c - m.size/5; d < -2 || d > 2 {
			t.Fatalf("%s owns %d of %d slots, want %d +- 2", b.ID, c, m.size, m.size/5)
		}
	}
	ips := clients(2000)
	before := map[string]string{}
	for _, ip := range ips {
		before[ip] = p.Pick(ip).ID
	}
	p.SetUp(p.Backends()[2], false)
	moved := 0
	for _, ip := range ips {
		if p.Pick(ip).ID != before[ip] {
			moved++
		}
	}
	if f := float64(moved) / float64(len(ips)); f < 0.15 || f > 0.30 {
		t.Fatalf("maglev moved %.2f of clients on one failure, want about 0.2", f)
	}
}

// stickylat: a backend whose connection count looks normal but which answers
// much more slowly than the others counts as overloaded and sheds clients.
func TestStickyLatShedsSlowBackend(t *testing.T) {
	plain := makePool(t, "sticky", 5)
	p := makePool(t, "stickylat", 5)
	slow := p.Backends()[0]
	for _, b := range p.Backends() {
		b.setLoad(1)
		b.Observe(2 * time.Millisecond)
	}
	slow.lat.Store(0)
	slow.Observe(40 * time.Millisecond)
	for _, b := range plain.Backends() {
		b.setLoad(1)
	}
	moved, homed := 0, 0
	for _, ip := range clients(400) {
		if plain.Pick(ip) == plain.Backends()[0] {
			homed++
			if p.Pick(ip) != slow {
				moved++
			}
		}
	}
	if homed == 0 || moved != homed {
		t.Fatalf("%d of %d clients of the slow backend moved away", moved, homed)
	}
}

// sticky-neither: no smoothing and no memory, so a momentary burst moves the
// client and nothing pins it to its new backend afterwards.
func TestStickyNeither(t *testing.T) {
	p := makePool(t, "sticky-neither", 5)
	ip := clients(1)[0]
	home := p.Pick(ip)
	for i := 0; i < 3; i++ {
		home.Acquire()
	}
	moved := p.Pick(ip)
	if moved == home {
		t.Fatal("sticky-neither should react to the instantaneous count")
	}
	for i := 0; i < 3; i++ {
		home.Release()
	}
	if p.Pick(ip) != home {
		t.Fatal("sticky-neither has no memory: the client should go straight back home")
	}
}

// stickydamp: a backend over the cap sheds at most one client per spillGap,
// unless it is at twice the cap.
func TestStickyDampLimitsSpills(t *testing.T) {
	plain := makePool(t, "consistent", 5)
	p := makePool(t, "stickydamp", 5)
	byID := map[string]*Backend{}
	for _, b := range p.Backends() {
		byID[b.ID] = b
	}
	// three clients whose ring home is the same backend
	var same []string
	var home *Backend
	for _, ip := range clients(500) {
		h := byID[plain.Pick(ip).ID]
		if home == nil {
			home = h
		}
		if h == home {
			same = append(same, ip)
		}
		if len(same) == 3 {
			break
		}
	}
	for _, b := range p.Backends() {
		b.setLoad(2)
	}
	home.setLoad(5) // average 2.6, limit 4.25: over the cap, under twice the cap
	if got := p.Pick(same[0]); got == home {
		t.Fatalf("first client was not spilled from an over-cap backend")
	}
	if got := p.Pick(same[1]); got != home {
		t.Fatalf("second client spilled within %v of the first", spillGap)
	}
	time.Sleep(spillGap + 10*time.Millisecond)
	if got := p.Pick(same[2]); got == home {
		t.Fatalf("no spill after the gap")
	}
	home.setLoad(20) // far over: average 5.6, limit 8, twice 16
	if got := p.Pick(same[1]); got == home {
		t.Fatalf("a backend at twice the cap kept its client")
	}
}
