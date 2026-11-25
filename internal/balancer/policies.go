package balancer

import (
	"fmt"
	"hash/fnv"
	"math"
	"math/rand/v2"
	"sort"
	"strconv"
	"sync"
	"sync/atomic"
	"time"
)

// New returns the policy with the given name. virtualNodes is used by the
// ring policies, epsilon by "bounded" and "sticky", maxAge only by "sticky".
func New(name string, virtualNodes int, epsilon float64, maxAge time.Duration) (Policy, error) {
	if virtualNodes <= 0 {
		virtualNodes = 100
	}
	switch name {
	case "roundrobin", "rr":
		return &RoundRobin{}, nil
	case "hash":
		return &ModHash{}, nil
	case "leastloaded", "ll":
		return &LeastLoaded{}, nil
	case "p2c":
		return &TwoChoices{}, nil
	case "latency":
		return &LatencyTwoChoices{}, nil
	case "maglev":
		return &Maglev{size: 65537}, nil
	case "consistent", "ch":
		return &Consistent{vnodes: virtualNodes}, nil
	case "bounded":
		if epsilon <= 0 {
			epsilon = 0.25
		}
		return &Bounded{Consistent: Consistent{vnodes: virtualNodes}, eps: epsilon}, nil
	case "sticky", "sticky-nosmooth", "sticky-nomemory", "sticky-neither", "sticky2c", "stickylat", "stickydamp":
		// The three suffixed names switch off one or both of sticky's
		// changes; they exist only for the ablation experiment.
		if epsilon <= 0 {
			epsilon = 0.25
		}
		if maxAge <= 0 {
			maxAge = 10 * time.Second
		}
		return &Sticky{Consistent: Consistent{vnodes: virtualNodes}, eps: epsilon, maxAge: maxAge,
			table: map[string]stickyEntry{}, name: name, lastSpill: map[*Backend]time.Time{},
			smooth:    name == "sticky" || name == "sticky-nomemory" || name == "sticky2c" || name == "stickylat" || name == "stickydamp",
			memory:    name == "sticky" || name == "sticky-nosmooth" || name == "sticky2c" || name == "stickylat" || name == "stickydamp",
			twoChoice: name == "sticky2c" || name == "stickylat",
			slowAware: name == "stickylat",
			damped:    name == "stickydamp"}, nil
	}
	return nil, fmt.Errorf("unknown policy %q", name)
}

// hash64 is FNV-1a followed by a splitmix64 finalizer. FNV alone spreads
// short, similar strings like "10.10.1.3" and "10.10.1.4" poorly.
func hash64(s string) uint64 {
	h := fnv.New64a()
	h.Write([]byte(s))
	x := h.Sum64()
	x ^= x >> 30
	x *= 0xbf58476d1ce4e5b9
	x ^= x >> 27
	x *= 0x94d049bb133111eb
	x ^= x >> 31
	return x
}

// RoundRobin ignores the client and cycles through the healthy backends.
type RoundRobin struct {
	healthy []*Backend
	next    atomic.Uint64
}

func (p *RoundRobin) Name() string               { return "roundrobin" }
func (p *RoundRobin) Rebuild(healthy []*Backend) { p.healthy = healthy }
func (p *RoundRobin) Pick(string) *Backend {
	n := p.next.Add(1) - 1
	return p.healthy[n%uint64(len(p.healthy))]
}

// ModHash is the textbook hash(client) mod N. Every client sticks to one
// backend, but when N changes almost every client moves.
type ModHash struct {
	healthy []*Backend
}

func (p *ModHash) Name() string               { return "hash" }
func (p *ModHash) Rebuild(healthy []*Backend) { p.healthy = healthy }
func (p *ModHash) Pick(clientIP string) *Backend {
	return p.healthy[hash64(clientIP)%uint64(len(p.healthy))]
}

// LeastLoaded sends each connection to the backend with the fewest open
// connections. Ties are broken by rotating the starting point, otherwise the
// first backend in the list would soak up every tie.
type LeastLoaded struct {
	healthy []*Backend
	next    atomic.Uint64
}

func (p *LeastLoaded) Name() string               { return "leastloaded" }
func (p *LeastLoaded) Rebuild(healthy []*Backend) { p.healthy = healthy }
func (p *LeastLoaded) Pick(string) *Backend {
	n := len(p.healthy)
	start := int(p.next.Add(1) % uint64(n))
	best := p.healthy[start]
	for i := 1; i < n; i++ {
		b := p.healthy[(start+i)%n]
		if b.Active() < best.Active() {
			best = b
		}
	}
	return best
}

// Maglev is the lookup table from Google's Maglev load balancer (Eisenbud
// et al., NSDI 2016). Each backend gets its own pseudo-random permutation of
// the table's slots (from an offset and a step derived from its name); the
// backends then take turns claiming their next free preferred slot until the
// table is full. Every backend ends up with almost exactly size/N slots, so
// load is spread far more evenly than on a ring with a few virtual nodes,
// and when a backend leaves, most slots keep their owner. A client is looked
// up at table[hash(client) mod size].
type Maglev struct {
	size  int // a prime, much larger than the number of backends
	table []*Backend
}

func (p *Maglev) Name() string { return "maglev" }

func (p *Maglev) Rebuild(healthy []*Backend) {
	m := uint64(p.size)
	n := len(healthy)
	if n == 0 {
		p.table = nil
		return
	}
	offset := make([]uint64, n)
	skip := make([]uint64, n)
	next := make([]uint64, n)
	for i, b := range healthy {
		offset[i] = hash64(b.ID+"#offset") % m
		skip[i] = hash64(b.ID+"#skip")%(m-1) + 1
	}
	table := make([]*Backend, p.size)
	filled := 0
	for filled < p.size {
		for i, b := range healthy {
			c := (offset[i] + next[i]*skip[i]) % m
			for table[c] != nil {
				next[i]++
				c = (offset[i] + next[i]*skip[i]) % m
			}
			table[c] = b
			next[i]++
			filled++
			if filled == p.size {
				break
			}
		}
	}
	p.table = table
}

func (p *Maglev) Pick(clientIP string) *Backend {
	return p.table[hash64(clientIP)%uint64(len(p.table))]
}

// spill is sticky2c's way out of an overloaded home backend. Walking on
// round the ring sends every client of a hot backend to the same neighbour,
// which then overloads in turn (we measured this "herding" at high load).
// Instead each client has two candidates — the next different backend after
// its home, and its own second position on the ring — and takes the less
// loaded one. Both are fixed per client, so a spilled client still lands in
// the same place next time. If both are over the cap, fall back to the walk.
func (p *Sticky) spill(clientIP string, i int, limit float64) *Backend {
	home := p.ring[i].b
	next := func(j int) *Backend {
		for n := 1; n <= len(p.ring); n++ {
			if b := p.ring[(j+n)%len(p.ring)].b; b != home {
				return b
			}
		}
		return home
	}
	a := next(i)
	j := p.home(clientIP + "#2")
	b := p.ring[j].b
	if b == home {
		b = next(j)
	}
	best := a
	if p.load(b) < p.load(a) {
		best = b
	}
	if p.load(best) < limit {
		return best
	}
	for n := 1; n < len(p.ring); n++ {
		if c := p.ring[(i+n)%len(p.ring)].b; p.load(c) < limit {
			return c
		}
	}
	return home
}

// LatencyTwoChoices picks two backends at random and sends the connection
// to the one with the lower expected cost: average connection time × (open
// connections + 1). The same idea as Finagle's and Linkerd's "peak EWMA"
// balancers; included as the latency-aware baseline for slow backends.
type LatencyTwoChoices struct {
	healthy []*Backend
}

func (p *LatencyTwoChoices) Name() string               { return "latency" }
func (p *LatencyTwoChoices) Rebuild(healthy []*Backend) { p.healthy = healthy }

func cost(b *Backend) float64 {
	lat := b.Latency()
	if lat == 0 {
		lat = 1 // no data yet: treat as fast so it gets tried
	}
	return lat * float64(b.Active()+1)
}

func (p *LatencyTwoChoices) Pick(string) *Backend {
	n := len(p.healthy)
	a := p.healthy[rand.IntN(n)]
	if n == 1 {
		return a
	}
	b := p.healthy[rand.IntN(n-1)]
	if b == a {
		b = p.healthy[n-1]
	}
	if cost(b) < cost(a) {
		return b
	}
	return a
}

// TwoChoices is "power of two choices" (Mitzenmacher, 2001): look at two
// backends picked at random and send the connection to the one with fewer
// open connections. Almost as good as scanning every backend, and what
// Envoy's least-request balancer does by default.
type TwoChoices struct {
	healthy []*Backend
}

func (p *TwoChoices) Name() string               { return "p2c" }
func (p *TwoChoices) Rebuild(healthy []*Backend) { p.healthy = healthy }
func (p *TwoChoices) Pick(string) *Backend {
	n := len(p.healthy)
	a := p.healthy[rand.IntN(n)]
	if n == 1 {
		return a
	}
	i := rand.IntN(n - 1)
	b := p.healthy[i]
	if b == a {
		b = p.healthy[n-1]
	}
	if b.Active() < a.Active() {
		return b
	}
	return a
}

// Consistent is a hash ring with virtual nodes. When a backend leaves, only
// the clients that were on it move; everyone else keeps their backend.
type Consistent struct {
	vnodes int
	ring   []ringPoint
}

type ringPoint struct {
	hash uint64
	b    *Backend
}

func (p *Consistent) Name() string { return "consistent" }

func (p *Consistent) Rebuild(healthy []*Backend) {
	ring := make([]ringPoint, 0, len(healthy)*p.vnodes)
	for _, b := range healthy {
		for i := 0; i < p.vnodes; i++ {
			ring = append(ring, ringPoint{hash64(b.ID + "#" + strconv.Itoa(i)), b})
		}
	}
	sort.Slice(ring, func(i, j int) bool { return ring[i].hash < ring[j].hash })
	p.ring = ring
}

// home is the index of the first ring point at or after the client's hash.
func (p *Consistent) home(clientIP string) int {
	h := hash64(clientIP)
	i := sort.Search(len(p.ring), func(i int) bool { return p.ring[i].hash >= h })
	if i == len(p.ring) {
		i = 0
	}
	return i
}

func (p *Consistent) Pick(clientIP string) *Backend {
	return p.ring[p.home(clientIP)].b
}

// Bounded is consistent hashing with bounded loads (Mirrokni, Thorup and
// Zadimoghaddam, SODA 2018; the same idea is in HAProxy's hash-balance-factor).
// A client goes to its usual place on the ring unless that backend already
// has more than (1+eps) times the average number of open connections; then
// it walks on round the ring to the next backend with room. Clients keep
// their backend almost all the time, but a few hot clients can no longer
// bury one backend while the others sit idle.
type Bounded struct {
	Consistent
	eps     float64
	healthy []*Backend
}

func (p *Bounded) Name() string { return "bounded" }

func (p *Bounded) Rebuild(healthy []*Backend) {
	p.Consistent.Rebuild(healthy)
	p.healthy = healthy
}

func (p *Bounded) Pick(clientIP string) *Backend {
	var total int64
	for _, b := range p.healthy {
		total += b.Active()
	}
	// +1 counts the connection we are placing now, so the limit is never 0.
	limit := int64(math.Ceil((1 + p.eps) * float64(total+1) / float64(len(p.healthy))))

	i := p.home(clientIP)
	for n := 0; n < len(p.ring); n++ {
		if b := p.ring[(i+n)%len(p.ring)].b; b.Active() < limit {
			return b
		}
	}
	return p.ring[i].b
}

// Sticky is our variant of bounded loads. Two changes:
//
//  1. The limit is checked against Load(), a ~100 ms moving average of open
//     connections, not the instantaneous count. With short connections the
//     instantaneous count is a small, jumpy integer and Bounded spills
//     clients on noise, throwing away their warm backend for nothing.
//  2. It remembers where each client went. A client that spilled keeps
//     going to its new backend (now warm) instead of bouncing back and forth,
//     and when a failed backend returns, its old clients don't all move back
//     at once: an entry is only re-checked against the ring once it is
//     maxAge old, so clients drift home one by one.
//
// A client still moves straight away if its backend dies or goes over the
// limit, so a backend that slows down (and so holds more connections) sheds
// clients even though its health check passes.
type Sticky struct {
	Consistent
	eps     float64
	maxAge  time.Duration
	healthy []*Backend

	mu    sync.Mutex
	table map[string]stickyEntry

	name      string
	smooth    bool // check the cap against Load() rather than Active()
	memory    bool // remember where each client went
	twoChoice bool // spill to the less loaded of two candidates, not the next on the ring
	slowAware bool // weight each backend's load by how slow it is compared with the others
	damped    bool // each backend sheds at most one client per spillGap (stickydamp)

	lastSpill map[*Backend]time.Time

	// set at the start of each Pick when slowAware: average connection time
	// over the healthy backends that have any
	avgLat float64
}

type stickyEntry struct {
	b     *Backend
	since time.Time
}

func (p *Sticky) Name() string { return p.name }

func (p *Sticky) load(b *Backend) float64 {
	l := float64(b.Active())
	if p.smooth {
		l = b.Load()
	}
	// stickylat: a backend that answers 4x slower than average counts as
	// carrying 4x its load, so a slow-but-healthy backend goes over the cap
	// and sheds clients even though its connection count looks normal.
	if p.slowAware && p.avgLat > 0 {
		if lat := b.Latency(); lat > 0 {
			l *= lat / p.avgLat
		}
	}
	return l
}

func (p *Sticky) averageLatency() float64 {
	var sum float64
	n := 0
	for _, b := range p.healthy {
		if lat := b.Latency(); lat > 0 {
			sum += lat
			n++
		}
	}
	if n == 0 {
		return 0
	}
	return sum / float64(n)
}

func (p *Sticky) Rebuild(healthy []*Backend) {
	p.Consistent.Rebuild(healthy)
	p.healthy = healthy
	// entries pointing at a backend that is down are dropped lazily in Pick
}

// limit is (1+eps) times the average smoothed load, plus one connection of
// slack so an almost idle pool never counts as overloaded.
func (p *Sticky) limit() float64 {
	var total float64
	for _, b := range p.healthy {
		total += p.load(b)
	}
	return (1+p.eps)*total/float64(len(p.healthy)) + 1
}

// spillGap is how often a stickydamp backend may push a client away. Under
// sticky, a backend over the cap sheds every client that arrives; each moved
// client is a cache miss somewhere else, which can push that backend over in
// turn (the feedback loop we saw at high load). Shedding at most one client
// per gap lets the cap act on sustained overload without the cascade.
const spillGap = 100 * time.Millisecond

// maySpill reports whether b may shed a client now, and uses up its turn if
// so. A backend at twice the limit always may: that is real trouble (a dead
// or very slow backend), not something to smooth over.
func (p *Sticky) maySpill(b *Backend, now time.Time, limit float64) bool {
	if p.load(b) >= 2*limit || now.Sub(p.lastSpill[b]) >= spillGap {
		p.lastSpill[b] = now
		return true
	}
	return false
}

// pickDamped is sticky with a spill budget: the client stays on its current
// backend (remembered, else its ring home) unless that backend is over the
// cap *and* has not shed a client in the last spillGap.
func (p *Sticky) pickDamped(clientIP string, limit float64, now time.Time) *Backend {
	i := p.home(clientIP)
	cur := p.ring[i].b
	e, remembered := p.table[clientIP]
	if remembered && e.b.Up() && now.Sub(e.since) < p.maxAge {
		cur = e.b
	} else {
		remembered = false
	}
	if p.load(cur) < limit || !p.maySpill(cur, now, limit) {
		if !remembered {
			p.table[clientIP] = stickyEntry{b: cur, since: now}
		}
		return cur
	}
	pick := cur
	for n := 0; n < len(p.ring); n++ {
		if b := p.ring[(i+n)%len(p.ring)].b; b != cur && p.load(b) < limit {
			pick = b
			break
		}
	}
	p.table[clientIP] = stickyEntry{b: pick, since: now}
	return pick
}

func (p *Sticky) Pick(clientIP string) *Backend {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.slowAware {
		p.avgLat = p.averageLatency()
	}
	limit := p.limit()
	now := time.Now()
	if p.damped {
		return p.pickDamped(clientIP, limit, now)
	}

	if e, ok := p.table[clientIP]; p.memory && ok && e.b.Up() && now.Sub(e.since) < p.maxAge && p.load(e.b) < limit {
		return e.b
	}

	i := p.home(clientIP)
	pick := p.ring[i].b
	if p.twoChoice && p.load(pick) >= limit {
		pick = p.spill(clientIP, i, limit)
	} else {
		for n := 0; n < len(p.ring); n++ {
			if b := p.ring[(i+n)%len(p.ring)].b; p.load(b) < limit {
				pick = b
				break
			}
		}
	}
	if p.memory {
		p.table[clientIP] = stickyEntry{b: pick, since: now}
	}
	return pick
}
