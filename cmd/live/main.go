// live is the classroom demo: a small web app that lets people send traffic
// through the switch and the load balancer from their phones, switch the
// LB's policy for everyone, and watch the result on a shared screen.
//
//	/          phone page: join with a name, send bursts, pick a policy
//	/screen    projector page: QR code, live numbers, leaderboard
//
// Every student sends from an address of their own (10.10.5.N), so the LB
// sees them as separate clients, and each tap sends AMPLIFY requests over
// about a second. A simulated crowd of 80 clients (the same addresses and
// Zipf skew as trafficgen) runs underneath at CROWD_RPS, so the backends'
// caches see a realistic number of clients even with a small class.
// Started by scripts/live.sh.
package main

import (
	"bufio"
	"embed"
	"encoding/json"
	"fmt"
	"hash/fnv"
	"io"
	"log"
	"math"
	mrand "math/rand"
	"math/rand/v2"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode"

	qrcode "github.com/skip2/go-qrcode"

	"acnlb/internal/config"
	"acnlb/internal/zipf"
)

//go:embed static
var static embed.FS

// The policies people can pick, with the one-line explanation the pages show
// and a short summary for the phone page: what the policy does and what you
// should expect to see.
var policies = []struct {
	Name    string `json:"name"`
	Desc    string `json:"desc"`
	Summary string `json:"summary"`
	Expect  string `json:"expect"`
}{
	{"roundrobin", "next backend in turn",
		"Each request goes to the next backend in turn: 1, 2, 3, 4, 5, 1, … The load is spread perfectly evenly, but the LB ignores who you are, so your requests land on every backend.",
		"Low cache hits and higher latency: no backend keeps you warm. In our tests p99 was 4–7× worse than the sticky policies."},
	{"leastloaded", "backend with the fewest open connections",
		"Each request goes to the backend with the fewest open connections right now, so a busy backend gets a rest.",
		"Even load, but like round robin it is not sticky: you are spread over all backends and see many cache misses."},
	{"p2c", "less busy of two random backends",
		"Power of two choices: pick two backends at random and send to the less busy one. Almost as even as least-loaded with far less bookkeeping; many real load balancers use it.",
		"Even load, few hot spots, but still not sticky, so cache hits stay low."},
	{"latency", "two random backends, lower latency × load wins",
		"Pick two random backends and score each by its recent latency × open connections; the lower score wins (the idea Finagle and Linkerd use).",
		"Routes around a slow backend quickly, but is not sticky, so caches stay cold."},
	{"hash", "hash(client IP) mod N",
		"Your client address is hashed and taken mod 5, so you always land on the same backend and its cache keeps you warm.",
		"High cache hits and low latency. The catch: if a backend fails, N changes and almost every client moves (~77% in our tests), all missing the cache at once."},
	{"consistent", "hash ring, 100 virtual nodes per backend",
		"Backends sit at 100 points each on a hash ring; your address maps to the next point clockwise. Sticky like hash, but a failure only moves the failed backend's own clients (~18%).",
		"High cache hits, low latency, and the highest capacity we measured. A hot client can make one backend busier than the rest."},
	{"maglev", "Google's Maglev lookup table",
		"Google's Maglev: a 65,537-slot table, filled so each backend owns an equal share. Your address picks a slot, and the slot picks the backend.",
		"Sticky and very even: high cache hits, and a failure moves only about the failed backend's share of clients."},
	{"bounded", "consistent hashing, no backend above 1.25× average",
		"Consistent hashing with bounded loads: you stay on your ring backend unless it already has more than 1.25× the average load; then you spill to the next one.",
		"Mostly sticky (good cache hits), with a cap so no backend becomes a hot spot."},
	{"sticky", "ours: bounded loads on smoothed load, with memory",
		"Our policy. The LB remembers which backend you went to and keeps you there, unless that backend's smoothed load is over the bound. When a failed backend comes back, almost nobody is moved back.",
		"Warm caches and low latency, and very few clients move after a failure or recovery."},
	{"sticky2c", "ours: sticky, spilling to the less busy of two",
		"Ours: like sticky, but when your backend is overloaded you spill to the less busy of two candidates instead of simply the next one on the ring.",
		"Sticky with smarter spills: overloads are spread out instead of pushed onto one neighbour."},
	{"stickylat", "ours: sticky2c, slow backends count as busier",
		"Ours: sticky2c where each backend's load is weighted by its latency, so a backend that is slow but still alive (a gray failure) counts as busier and sheds clients.",
		"Same as sticky when all is well; did best of all in our slow-backend test."},
	{"stickydamp", "ours: sticky with a spill budget",
		"Ours: sticky with a spill budget. An overloaded backend may push away at most one client every 100 ms, because each moved client is a cache miss somewhere else that can overload the next backend.",
		"Sticky and calm under spikes: no stampede of moved clients."},
}

const (
	maxUsers       = 60 // addresses 10.10.5.1-60
	window         = 5 * time.Second
	policyCooldown = 5 * time.Second
	lbControl      = "http://10.20.0.10:9100"
)

var (
	cfg       *config.Config
	target    string
	timeout   = 2 * time.Second
	amplify   = 100
	joinURL   = "http://localhost:8000"
	adminKey  string
	qrPNG     []byte
	inflight  = make(chan struct{}, 4000) // beyond this, requests are dropped (and count as failed)
	reqNum    atomic.Uint64
	crowdRPS  atomic.Int64
	crowdSent atomic.Int64
	maxRPS    int64       = 3600 // max drive's crowd rate: the clean capacity we measured on the Mac
	driving   atomic.Bool        // max drive is on
	lbClient  = &http.Client{Timeout: time.Second}
	st        = &state{byName: map[string]*user{}}
)

func main() {
	var err error
	cfg, err = config.Load("config.yaml")
	if err != nil {
		log.Fatalf("failed to load config: %v", err)
	}
	target = net.JoinHostPort(cfg.Switch.ClientIP, strconv.Itoa(cfg.Server.TCPPort))
	if cfg.Traffic.Timeout > 0 {
		timeout = cfg.Traffic.Timeout
	}
	if n, err := strconv.Atoi(os.Getenv("AMPLIFY")); err == nil && n > 0 && n <= 1000 {
		amplify = n
	}
	crowdRPS.Store(600)
	if n, err := strconv.Atoi(os.Getenv("CROWD_RPS")); err == nil && n >= 0 {
		crowdRPS.Store(int64(n))
	}
	if n, err := strconv.ParseInt(os.Getenv("MAX_RPS"), 10, 64); err == nil && n >= 100 && n <= 10000 {
		maxRPS = n
	}
	if u := os.Getenv("PUBLIC_URL"); u != "" {
		joinURL = u
	}
	adminKey = os.Getenv("LIVE_ADMIN")
	if qrPNG, err = qrcode.Encode(joinURL, qrcode.Medium, 640); err != nil {
		log.Fatalf("qr code: %v", err)
	}
	if err := addAliases(); err != nil {
		log.Fatal(err)
	}

	go pollLB()
	go runCrowd()
	go keepHistory()

	mux := http.NewServeMux()
	mux.HandleFunc("/", page("static/index.html"))
	mux.HandleFunc("/screen", page("static/screen.html"))
	mux.HandleFunc("/qr.png", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "image/png")
		w.Write(qrPNG)
	})
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, r *http.Request) { fmt.Fprintln(w, "ok") })
	mux.HandleFunc("/api/join", handleJoin)
	mux.HandleFunc("/api/burst", handleBurst)
	mux.HandleFunc("/api/policy", handlePolicy)
	mux.HandleFunc("/api/crowd", handleCrowd)
	mux.HandleFunc("/api/maxdrive", handleMaxDrive)
	mux.HandleFunc("/api/backend", handleBackend)
	mux.HandleFunc("/api/me", handleMe)
	mux.HandleFunc("/api/stats", handleStats)

	log.Printf("live demo on :8000, join URL %s, amplify x%d, crowd %d req/s", joinURL, amplify, crowdRPS.Load())
	log.Fatal(http.ListenAndServe(":8000", mux))
}

func page(name string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if name == "static/index.html" && r.URL.Path != "/" {
			http.NotFound(w, r)
			return
		}
		b, err := static.ReadFile(name)
		if err != nil {
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		w.Write(b)
	}
}

// addAliases gives this container the addresses it sends from: the 80 crowd
// clients (10.10.1-4.1-20, as in trafficgen) and one per student
// (10.10.5.1-60), on the interface that sits on client-net.
func addAliases() error {
	dev := ""
	ifaces, _ := net.Interfaces()
	for _, ifc := range ifaces {
		addrs, _ := ifc.Addrs()
		for _, a := range addrs {
			if n, ok := a.(*net.IPNet); ok {
				if ip := n.IP.To4(); ip != nil && ip[0] == 10 && ip[1] == 10 {
					dev = ifc.Name
				}
			}
		}
	}
	if dev == "" {
		return fmt.Errorf("no interface on client-net (10.10.0.0/16)")
	}
	var ips []string
	for r := 1; r <= 4; r++ {
		for i := 1; i <= 20; i++ {
			ips = append(ips, fmt.Sprintf("10.10.%d.%d", r, i))
		}
	}
	for i := 0; i < maxUsers; i++ {
		ips = append(ips, studentIP(i))
	}
	for _, ip := range ips {
		out, err := exec.Command("ip", "addr", "add", ip+"/16", "dev", dev).CombinedOutput()
		if err != nil && !strings.Contains(string(out), "exists") {
			return fmt.Errorf("ip addr add %s: %v: %s", ip, err, out)
		}
	}
	return nil
}

func studentIP(i int) string { return fmt.Sprintf("10.10.5.%d", i+1) }

// ---- sending -------------------------------------------------------------

type result struct {
	backend string
	ok, hit bool
	lat     float64 // ms; failures count as the full timeout
}

// send makes one TCP request from address src through the switch, the same
// exchange trafficgen does: "REQ ..." out, "RESP <req> <key> <backend>
// <seen_ip> <hit|miss>" back.
func send(src, region string, key int, who string) (r result) {
	r.lat = float64(timeout.Milliseconds())
	select {
	case inflight <- struct{}{}:
		defer func() { <-inflight }()
	default:
		return r
	}
	start := time.Now()
	d := net.Dialer{Timeout: timeout, LocalAddr: &net.TCPAddr{IP: net.ParseIP(src)}}
	conn, err := d.Dial("tcp", target)
	if err != nil {
		return r
	}
	defer conn.Close()
	conn.SetDeadline(start.Add(timeout))
	tag := ""
	if who != "" {
		tag = " who=" + url.QueryEscape(who) // the backends log whose request it is
	}
	fmt.Fprintf(conn, "REQ live-%d %d %s %d%s\n", reqNum.Add(1), key, region, start.UnixNano(), tag)
	line, err := bufio.NewReader(conn).ReadString('\n')
	if err != nil {
		return r
	}
	if f := strings.Fields(line); len(f) >= 6 && f[0] == "RESP" {
		r = result{backend: f[3], ok: true, hit: f[5] == "hit",
			lat: float64(time.Since(start).Microseconds()) / 1000}
	}
	return r
}

// runCrowd is the simulated background: Poisson arrivals at CROWD_RPS, keys
// from the config's Zipf distribution, and the key decides which of the 80
// crowd clients sends it, exactly as trafficgen does.
func runCrowd() {
	keys, alpha := cfg.Traffic.Keys, cfg.Traffic.ZipfAlpha
	if keys <= 0 {
		keys = 1000
	}
	if alpha <= 0 {
		alpha = 1.0
	}
	z := zipf.New(keys, alpha)
	r := mrand.New(mrand.NewSource(cfg.Traffic.Seed + 1))
	next := time.Now()
	for {
		rate := float64(crowdRPS.Load())
		if rate <= 0 {
			time.Sleep(200 * time.Millisecond)
			next = time.Now()
			continue
		}
		next = next.Add(time.Duration(r.ExpFloat64() / rate * float64(time.Second)))
		if d := time.Until(next); d > 0 {
			time.Sleep(d)
		} else if d < -time.Second {
			next = time.Now() // after a stall or a rate change, don't fire a catch-up burst
		}
		key := z.Sample(r)
		h := fnv.New32a()
		fmt.Fprintf(h, "%d", key)
		ip := fmt.Sprintf("10.10.%d.%d", r.Intn(4)+1, h.Sum32()%20+1)
		go func() {
			res := send(ip, "crowd", key, "")
			crowdSent.Add(1)
			st.record(sample{t: time.Now(), user: -1, r: res})
		}()
	}
}

// ---- state ---------------------------------------------------------------

type sample struct {
	t    time.Time
	user int // index into state.users; -1 for the crowd
	r    result
}

type burstSummary struct {
	Sent     int            `json:"sent"`
	OK       int            `json:"ok"`
	Hits     int            `json:"hits"`
	Backends map[string]int `json:"backends"`
	P50      float64        `json:"p50_ms"`
	P99      float64        `json:"p99_ms"`
	Policy   string         `json:"policy"`
}

type user struct {
	name, ip string
	device   string // e.g. "iPhone 15 / 16 · Safari", worked out by the phone page
	kind     string // iPhone, iPad, Android, Mac, Windows, ...
	busy     atomic.Bool
	sent, ok atomic.Int64
	mu       sync.Mutex
	last     *burstSummary
}

type lbStatus struct {
	Policy   string `json:"policy"`
	Backends []struct {
		ID      string `json:"id"`
		Up      bool   `json:"up"`
		Removed bool   `json:"removed"` // taken out by the presenter
		Active  int64  `json:"active"`
		Served  int64  `json:"served"`
	} `json:"backends"`
}

type point struct {
	T      int64   `json:"t"`
	RPS    float64 `json:"rps"`
	P50    float64 `json:"p50"`
	P99    float64 `json:"p99"`
	Hit    float64 `json:"hit"`
	OK     float64 `json:"ok"` // requests answered in this second
	Policy string  `json:"policy"`
}

type event struct {
	t    time.Time
	text string
}

type state struct {
	mu       sync.Mutex
	users    []*user
	byName   map[string]*user
	samples  []sample // the last `window` of finished requests
	policy   string
	policyBy string
	policyAt time.Time
	lb       *lbStatus
	history  []point
	events   []event
	peak     float64 // most requests answered in one second, since start or since max drive began
	before   int64   // crowd rate to go back to when max drive stops
}

func (s *state) record(x sample) {
	s.mu.Lock()
	s.samples = append(s.samples, x)
	s.mu.Unlock()
}

func (s *state) addEvent(text string) { // s.mu held
	s.events = append(s.events, event{time.Now(), text})
	if len(s.events) > 30 {
		s.events = s.events[len(s.events)-30:]
	}
}

func (s *state) policyName() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.policy
}

// pollLB keeps a copy of the LB's view (policy, backends up/down, open
// connections) and turns changes into events for the screen.
func pollLB() {
	for range time.Tick(500 * time.Millisecond) {
		lb, err := fetchLB()
		if err != nil {
			continue
		}
		st.mu.Lock()
		if st.lb != nil {
			for i, b := range lb.Backends {
				// removals by the presenter get their own event (handleBackend)
				if i < len(st.lb.Backends) && st.lb.Backends[i].Up != b.Up && !b.Removed && !st.lb.Backends[i].Removed {
					if b.Up {
						st.addEvent(b.ID + " is back up")
					} else {
						st.addEvent(b.ID + " went down")
					}
				}
			}
		}
		if st.policy == "" {
			st.policy = lb.Policy
			st.addEvent("load balancer running " + lb.Policy)
		}
		st.lb = &lb
		st.mu.Unlock()
	}
}

func fetchLB() (lbStatus, error) {
	var lb lbStatus
	resp, err := lbClient.Get(lbControl + "/status")
	if err != nil {
		return lb, err
	}
	defer resp.Body.Close()
	err = json.NewDecoder(resp.Body).Decode(&lb)
	return lb, err
}

func percentiles(lat []float64) (p50, p99 float64) {
	if len(lat) == 0 {
		return 0, 0
	}
	sort.Float64s(lat)
	at := func(q float64) float64 { return lat[int(q*float64(len(lat)-1))] }
	return at(0.5), at(0.99)
}

// keepHistory drops samples older than the window and adds one point per
// second to the screen's charts.
func keepHistory() {
	for range time.Tick(time.Second) {
		now := time.Now()
		st.mu.Lock()
		cut := 0
		for cut < len(st.samples) && now.Sub(st.samples[cut].t) > window {
			cut++
		}
		st.samples = append([]sample(nil), st.samples[cut:]...)
		var lat []float64
		hits, ok := 0, 0
		for _, x := range st.samples {
			if now.Sub(x.t) <= time.Second {
				lat = append(lat, x.r.lat)
				if x.r.ok {
					ok++
					if x.r.hit {
						hits++
					}
				}
			}
		}
		p50, p99 := percentiles(lat)
		pt := point{T: now.Unix(), RPS: float64(len(lat)), P50: p50, P99: p99, Policy: st.policy}
		if ok > 0 {
			pt.Hit = float64(hits) / float64(ok)
		}
		pt.OK = float64(ok)
		st.peak = math.Max(st.peak, pt.OK)
		st.history = append(st.history, pt)
		if len(st.history) > 120 {
			st.history = st.history[len(st.history)-120:]
		}
		st.mu.Unlock()
	}
}

// ---- handlers ------------------------------------------------------------

func writeJSON(w http.ResponseWriter, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	json.NewEncoder(w).Encode(v)
}

// cleanName keeps a name printable and at most 20 characters.
func cleanName(s string) string { return clip(s, 20) }

// clip keeps s printable, on one line and at most n characters.
func clip(s string, n int) string {
	var b strings.Builder
	k := 0
	for _, c := range strings.Join(strings.Fields(s), " ") {
		if !unicode.IsPrint(c) {
			continue
		}
		b.WriteRune(c)
		if k++; k == n {
			break
		}
	}
	return b.String()
}

// setDevice records the device the phone page reports (its own guess from
// the user agent and screen size; an iPhone does not say which model it is).
func setDevice(u *user, r *http.Request) {
	dev, kind := clip(r.FormValue("device"), 40), clip(r.FormValue("kind"), 12)
	if dev == "" {
		return
	}
	st.mu.Lock()
	u.device, u.kind = dev, kind
	st.mu.Unlock()
}

// getUser finds a user by name, creating one if create is set. Names are
// case-insensitive, so reopening the page keeps your address and totals.
func getUser(name string, create bool) (*user, int, error) {
	name = cleanName(name)
	if name == "" {
		return nil, 0, fmt.Errorf("enter a name first")
	}
	st.mu.Lock()
	defer st.mu.Unlock()
	if u, ok := st.byName[strings.ToLower(name)]; ok {
		for i, x := range st.users {
			if x == u {
				return u, i, nil
			}
		}
	}
	if !create {
		return nil, 0, fmt.Errorf("join first")
	}
	if len(st.users) >= maxUsers {
		return nil, 0, fmt.Errorf("the class is full (%d people)", maxUsers)
	}
	u := &user{name: name, ip: studentIP(len(st.users))}
	st.users = append(st.users, u)
	st.byName[strings.ToLower(name)] = u
	st.addEvent(name + " joined")
	return u, len(st.users) - 1, nil
}

func handleJoin(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "POST only", http.StatusMethodNotAllowed)
		return
	}
	u, _, err := getUser(r.FormValue("name"), true)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadRequest)
		return
	}
	setDevice(u, r)
	writeJSON(w, map[string]any{"name": u.name, "ip": u.ip, "amplify": amplify})
}

func handleBurst(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "POST only", http.StatusMethodNotAllowed)
		return
	}
	u, idx, err := getUser(r.FormValue("name"), true)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadRequest)
		return
	}
	setDevice(u, r)
	if !u.busy.CompareAndSwap(false, true) {
		writeJSON(w, map[string]any{"started": false})
		return
	}
	go runBurst(u, idx)
	writeJSON(w, map[string]any{"started": true})
}

// runBurst sends `amplify` requests from the user's address, spread over
// about a second, and keeps a summary for their page.
func runBurst(u *user, idx int) {
	defer u.busy.Store(false)
	sum := &burstSummary{Backends: map[string]int{}, Policy: st.policyName()}
	var mu sync.Mutex
	var lat []float64
	var wg sync.WaitGroup
	gap := time.Second / time.Duration(amplify)
	for i := 0; i < amplify; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			res := send(u.ip, "classroom", rand.IntN(1000)+1, u.name)
			st.record(sample{t: time.Now(), user: idx, r: res})
			u.sent.Add(1)
			mu.Lock()
			defer mu.Unlock()
			sum.Sent++
			lat = append(lat, res.lat)
			if res.ok {
				u.ok.Add(1)
				sum.OK++
				sum.Backends[res.backend]++
				if res.hit {
					sum.Hits++
				}
			}
		}()
		time.Sleep(gap)
	}
	wg.Wait()
	sum.P50, sum.P99 = percentiles(lat)
	u.mu.Lock()
	u.last = sum
	u.mu.Unlock()
}

func handlePolicy(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "POST only", http.StatusMethodNotAllowed)
		return
	}
	want := r.FormValue("policy")
	valid := false
	for _, p := range policies {
		valid = valid || p.Name == want
	}
	if !valid {
		http.Error(w, "unknown policy", http.StatusBadRequest)
		return
	}
	who := cleanName(r.FormValue("name"))
	if who == "" {
		who = "someone"
	}

	if driving.Load() {
		http.Error(w, "the presenter is running max drive; policy switching is paused", http.StatusConflict)
		return
	}
	st.mu.Lock()
	if left := policyCooldown - time.Since(st.policyAt); left > 0 {
		st.mu.Unlock()
		http.Error(w, fmt.Sprintf("the policy just changed, try again in %.0f s", math.Ceil(left.Seconds())), http.StatusTooManyRequests)
		return
	}
	if want == st.policy {
		st.mu.Unlock()
		writeJSON(w, map[string]any{"policy": want})
		return
	}
	st.policyAt = time.Now() // hold the cooldown while we ask the LB
	st.mu.Unlock()

	err := setLBPolicy(want)
	st.mu.Lock()
	defer st.mu.Unlock()
	if err != nil {
		st.policyAt = time.Time{}
		http.Error(w, "could not switch: "+err.Error(), http.StatusBadGateway)
		return
	}
	st.policy, st.policyBy = want, who
	st.addEvent(who + " switched the policy to " + want)
	writeJSON(w, map[string]any{"policy": want})
}

// setLBPolicy asks the load balancer to switch policy.
func setLBPolicy(name string) error {
	resp, err := lbClient.Post(lbControl+"/policy?name="+name, "text/plain", nil)
	if err != nil {
		return err
	}
	io.Copy(io.Discard, resp.Body)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("load balancer said %s", resp.Status)
	}
	return nil
}

// handleCrowd sets the simulated crowd's rate; presenter only (LIVE_ADMIN).
// Capped at 1,500: on a laptop, a crowd much above 1,200 req/s plus a full
// class pushes the backends far enough that a policy switch (every moved
// client is a cache miss) can make health checks time out and cascade.
func handleCrowd(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost || adminKey == "" || r.FormValue("key") != adminKey {
		http.Error(w, "forbidden", http.StatusForbidden)
		return
	}
	if driving.Load() {
		http.Error(w, "stop max drive first", http.StatusConflict)
		return
	}
	n, err := strconv.Atoi(r.FormValue("rps"))
	if err != nil || n < 0 || n > 1500 {
		http.Error(w, "rps must be 0-1500", http.StatusBadRequest)
		return
	}
	crowdRPS.Store(int64(n))
	st.mu.Lock()
	st.addEvent(fmt.Sprintf("crowd set to %d req/s", n))
	st.mu.Unlock()
	writeJSON(w, map[string]any{"crowd_rps": n})
}

// handleMaxDrive is the presenter's "max drive" button (LIVE_ADMIN only). On:
// switch the LB to consistent hashing, the policy with the highest capacity
// we measured, and raise the crowd to MAX_RPS in steps of 600 req/s every 2 s
// so the chart climbs. Policy switching from phones is paused meanwhile:
// moving warm clients at this load cascades (see handleCrowd). Off: the crowd
// goes back to its rate from before; the policy stays.
func handleMaxDrive(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost || adminKey == "" || r.FormValue("key") != adminKey {
		http.Error(w, "forbidden", http.StatusForbidden)
		return
	}
	if r.FormValue("on") != "1" {
		st.mu.Lock()
		if driving.CompareAndSwap(true, false) {
			crowdRPS.Store(st.before)
			st.addEvent(fmt.Sprintf("max drive stopped: peak %s req/s answered", thousands(st.peak)))
		}
		st.mu.Unlock()
		writeJSON(w, map[string]any{"driving": false})
		return
	}
	if !driving.CompareAndSwap(false, true) {
		writeJSON(w, map[string]any{"driving": true})
		return
	}
	if err := setLBPolicy("consistent"); err != nil {
		driving.Store(false)
		http.Error(w, "could not switch the policy: "+err.Error(), http.StatusBadGateway)
		return
	}
	st.mu.Lock()
	st.before = crowdRPS.Load()
	st.policy, st.policyBy, st.policyAt = "consistent", "the presenter", time.Now()
	st.peak = 0
	st.addEvent(fmt.Sprintf("MAX DRIVE: consistent hashing, crowd up to %s req/s", thousands(float64(maxRPS))))
	st.mu.Unlock()
	go func() {
		for {
			st.mu.Lock()
			if !driving.Load() {
				st.mu.Unlock()
				return
			}
			n := min(crowdRPS.Load()+600, maxRPS)
			crowdRPS.Store(n)
			st.mu.Unlock()
			if n >= maxRPS {
				return
			}
			time.Sleep(2 * time.Second)
		}
	}()
	writeJSON(w, map[string]any{"driving": true})
}

// handleBackend takes a backend out of the LB's pool or puts it back;
// presenter only (LIVE_ADMIN). Backends 6-10 start out removed, so "add"
// grows the pool beyond five.
func handleBackend(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost || adminKey == "" || r.FormValue("key") != adminKey {
		http.Error(w, "forbidden", http.StatusForbidden)
		return
	}
	id, out := r.FormValue("id"), r.FormValue("removed") == "1"
	st.mu.Lock()
	known, inPool := false, 0
	if st.lb != nil {
		for _, b := range st.lb.Backends {
			known = known || b.ID == id
			if !b.Removed && b.ID != id {
				inPool++
			}
		}
	}
	st.mu.Unlock()
	if !known {
		http.Error(w, "unknown backend", http.StatusNotFound)
		return
	}
	if out && inPool == 0 {
		http.Error(w, "that is the last backend in the pool", http.StatusConflict)
		return
	}
	flag := "0"
	if out {
		flag = "1"
	}
	resp, err := lbClient.Post(lbControl+"/backend?id="+url.QueryEscape(id)+"&removed="+flag, "text/plain", nil)
	if err == nil {
		io.Copy(io.Discard, resp.Body)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			err = fmt.Errorf("load balancer said %s", resp.Status)
		}
	}
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadGateway)
		return
	}
	if lb, err := fetchLB(); err == nil { // count from the LB itself: st.lb can be half a second old
		inPool = 0
		for _, b := range lb.Backends {
			if !b.Removed {
				inPool++
			}
		}
	}
	st.mu.Lock()
	if out {
		st.addEvent(fmt.Sprintf("presenter removed %s: %d backends now", id, inPool))
	} else {
		st.addEvent(fmt.Sprintf("presenter added %s: %d backends now", id, inPool))
	}
	st.mu.Unlock()
	writeJSON(w, map[string]any{"id": id, "removed": out})
}

// thousands formats 3612.4 as "3,612".
func thousands(x float64) string {
	s := strconv.FormatInt(int64(math.Round(x)), 10)
	for i := len(s) - 3; i > 0; i -= 3 {
		s = s[:i] + "," + s[i:]
	}
	return s
}

func handleMe(w http.ResponseWriter, r *http.Request) {
	u, _, err := getUser(r.FormValue("name"), false)
	if err != nil {
		http.Error(w, err.Error(), http.StatusNotFound)
		return
	}
	u.mu.Lock()
	last := u.last
	u.mu.Unlock()
	st.mu.Lock()
	rank := 1
	for _, x := range st.users {
		if x.sent.Load() > u.sent.Load() {
			rank++
		}
	}
	out := map[string]any{
		"name": u.name, "ip": u.ip, "sent": u.sent.Load(), "ok": u.ok.Load(), "busy": u.busy.Load(),
		"last": last, "rank": rank, "people": len(st.users), "amplify": amplify,
		"policy": st.policy, "policy_by": st.policyBy, "policies": policies,
		"cooldown": math.Max(0, (policyCooldown - time.Since(st.policyAt)).Seconds()),
		"locked":   driving.Load(),
	}
	st.mu.Unlock()
	writeJSON(w, out)
}

func handleStats(w http.ResponseWriter, r *http.Request) {
	now := time.Now()
	st.mu.Lock()
	defer st.mu.Unlock()

	type backendOut struct {
		ID      string  `json:"id"`
		Up      bool    `json:"up"`
		Removed bool    `json:"removed"`
		Active  int64   `json:"active"`
		RPS     float64 `json:"rps"`
		Hit     float64 `json:"hit"`
	}
	type userOut struct {
		Name   string  `json:"name"`
		IP     string  `json:"ip"`
		Device string  `json:"device"`
		Kind   string  `json:"kind"`
		Sent   int64   `json:"sent"`
		RPS    float64 `json:"rps"`
		Busy   bool    `json:"busy"`
	}

	secs := window.Seconds()
	var lat []float64
	ok, hits, crowd := 0, 0, 0
	perBackend := map[string][2]int{} // requests, hits
	perUser := map[int]int{}
	for _, x := range st.samples {
		if now.Sub(x.t) > window {
			continue
		}
		lat = append(lat, x.r.lat)
		if x.user < 0 {
			crowd++
		} else {
			perUser[x.user]++
		}
		if x.r.ok {
			ok++
			c := perBackend[x.r.backend]
			c[0]++
			if x.r.hit {
				hits++
				c[1]++
			}
			perBackend[x.r.backend] = c
		}
	}
	p50, p99 := percentiles(lat)

	var backends []backendOut
	if st.lb != nil {
		for _, b := range st.lb.Backends {
			c := perBackend[b.ID]
			bo := backendOut{ID: b.ID, Up: b.Up, Removed: b.Removed, Active: b.Active, RPS: float64(c[0]) / secs}
			if c[0] > 0 {
				bo.Hit = float64(c[1]) / float64(c[0])
			}
			backends = append(backends, bo)
		}
	}
	var users []userOut
	for i, u := range st.users {
		users = append(users, userOut{u.name, u.ip, u.device, u.kind, u.sent.Load(), float64(perUser[i]) / secs, u.busy.Load()})
	}
	sort.SliceStable(users, func(i, j int) bool { return users[i].Sent > users[j].Sent })

	var events []map[string]any
	for i := len(st.events) - 1; i >= 0 && len(events) < 20; i-- { // the screen shows as many as fit
		events = append(events, map[string]any{"ago": now.Sub(st.events[i].t).Seconds(), "text": st.events[i].text})
	}
	out := map[string]any{
		"join_url": joinURL, "amplify": amplify, "lb_ok": st.lb != nil,
		"policy": st.policy, "policy_by": st.policyBy, "policy_ago": now.Sub(st.policyAt).Seconds(),
		"rps": float64(len(lat)) / secs, "p50": p50, "p99": p99,
		"backends": backends, "users": users, "events": events, "history": st.history,
		"crowd_rps": crowdRPS.Load(), "crowd_now": float64(crowd) / secs, "crowd_sent": crowdSent.Load(),
		"driving": driving.Load(), "max_rps": maxRPS, "peak": st.peak,
	}
	if len(lat) > 0 {
		out["fail_pct"] = 100 * float64(len(lat)-ok) / float64(len(lat))
	}
	if ok > 0 {
		out["hit"] = float64(hits) / float64(ok)
	}
	writeJSON(w, out)
}
