// backend is one server in the pool behind the load balancer. It answers the
// generator's requests over TCP, UDP and HTTP, but unlike the old echo server
// it does some "work" first: it has a fixed number of workers, so requests
// queue when it is busy, and it keeps a small LRU of recently seen clients
// (their session state). A client that is in the cache is cheap to serve,
// one that isn't is expensive.
// That is what makes the routing policy matter: spreading load evenly keeps
// queues short, sending the same client to the same backend keeps the cache
// warm, and the policies trade one against the other.
package main

import (
	"bufio"
	"container/list"
	"fmt"
	"log"
	"math/rand"
	"net"
	"net/http"
	"net/url"
	"os"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"acnlb/internal/config"
	"acnlb/internal/proxyline"
)

var (
	serverID = "server-1"
	csvMu    sync.Mutex
	csvFile  *os.File

	workers  chan struct{} // nil means no limit
	cache    *lru
	byKey    bool // cache request keys instead of clients
	hitTime  time.Duration
	missTime time.Duration

	// Gray failure: from slowAfter after start-up, every request takes
	// slowFactor times longer. The backend still answers health checks.
	started    = time.Now()
	slowFactor = 1.0
	slowAfter  time.Duration

	// BACKEND_LOG (set by scripts/live.sh only) prints what this backend is
	// doing to its container log: "summary" one line a second with who sent
	// the requests, "each" also one line per request from a named person.
	logMode string
	tally   = &stats{who: map[string]int{}}
)

func main() {
	if sid := os.Getenv("SERVER_ID"); sid != "" {
		serverID = sid
	}
	if f, err := strconv.ParseFloat(os.Getenv("SLOW_FACTOR"), 64); err == nil && f > 0 {
		slowFactor = f
	}
	if d, err := time.ParseDuration(os.Getenv("SLOW_AFTER")); err == nil {
		slowAfter = d
	}

	logMode = os.Getenv("BACKEND_LOG")

	cfg, err := config.Load("config.yaml")
	if err != nil {
		log.Fatalf("failed to load config: %v", err)
	}
	if cfg.Backend.Workers > 0 {
		workers = make(chan struct{}, cfg.Backend.Workers)
	}
	cache = newLRU(cfg.Backend.CacheSize)
	byKey = cfg.Backend.CacheKey == "key"
	hitTime, missTime = cfg.Backend.HitTime, cfg.Backend.MissTime

	// One file per backend. Append, because a backend that is stopped and
	// started again during a churn run keeps writing to the same file.
	os.MkdirAll("/results", 0755)
	name := "/results/" + serverID + ".csv"
	f, err := os.OpenFile(name, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0666)
	if err != nil {
		f, _ = os.OpenFile(serverID+".csv", os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0666)
	}
	csvFile = f
	defer csvFile.Close()
	if st, _ := csvFile.Stat(); st != nil && st.Size() == 0 {
		csvFile.WriteString("ts_unix_ms,proto,src_ip,region,key,req_id,cache,queue_us,service_us\n")
	}

	go serveTCP(":" + strconv.Itoa(cfg.Server.TCPPort))
	go serveUDP(":" + strconv.Itoa(cfg.Server.UDPPort))
	go serveHTTP(":" + strconv.Itoa(cfg.Server.HTTPPort))

	log.Printf("%s up: workers=%d cache=%d hit=%v miss=%v", serverID, cfg.Backend.Workers, cfg.Backend.CacheSize, hitTime, missTime)
	if slowFactor != 1 {
		log.Printf("%s will be %.1fx slower after %v", serverID, slowFactor, slowAfter)
	}
	if logMode != "" {
		log.Printf("%s logging requests (%s)", serverID, logMode)
		go logSummaries(cap(workers))
	}
	select {}
}

// work waits for a free worker, then spends a random, exponentially
// distributed time on the request: mean hitTime if cacheKey is cached,
// missTime if it isn't.
func work(cacheKey string) (hit bool, queued, served time.Duration) {
	start := time.Now()
	if workers != nil {
		workers <- struct{}{}
		defer func() { <-workers }()
	}
	got := time.Now()
	queued = got.Sub(start)

	hit = cache.touch(cacheKey)
	mean := missTime
	if hit {
		mean = hitTime
	}
	if slowFactor != 1 && time.Since(started) >= slowAfter {
		mean = time.Duration(float64(mean) * slowFactor)
	}
	if mean > 0 {
		time.Sleep(time.Duration(rand.ExpFloat64() * float64(mean)))
	}
	return hit, queued, time.Since(got)
}

// whoOf finds the optional "who=<name>" field the live demo appends to a
// request (after the four the generator sends), so the logs can show whose
// request it is. Everything else ignores it.
func whoOf(fields []string) string {
	for _, f := range fields {
		if v, ok := strings.CutPrefix(f, "who="); ok {
			if name, err := url.QueryUnescape(v); err == nil {
				return name
			}
		}
	}
	return ""
}

func handle(proto, srcIP, region, key, reqID, who string) string {
	cacheKey := srcIP
	if byKey {
		cacheKey = key
	}
	hit, queued, served := work(cacheKey)
	result := "miss"
	if hit {
		result = "hit"
	}
	ts := time.Now().UnixMilli()
	csvMu.Lock()
	fmt.Fprintf(csvFile, "%d,%s,%s,%s,%s,%s,%s,%d,%d\n", ts, proto, srcIP, region, key, reqID, result,
		queued.Microseconds(), served.Microseconds())
	csvMu.Unlock()
	if logMode != "" {
		tally.add(who, region, hit, queued, served)
		if logMode == "each" && who != "" {
			log.Printf("%s: %s (%s) key %s, %s, waited %.1f ms, worked %.1f ms", serverID, who, srcIP, key, result,
				float64(queued.Microseconds())/1000, float64(served.Microseconds())/1000)
		}
	}
	return fmt.Sprintf("RESP %s %s %s %s %s\n", reqID, key, serverID, srcIP, result)
}

func serveTCP(addr string) {
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		log.Fatalf("tcp listen error: %v", err)
	}

	pln := &proxyline.Listener{Listener: ln}
	log.Printf("Listening TCP on %s", addr)

	for {
		conn, err := pln.Accept()
		if err != nil {
			continue
		}
		go handleTCP(conn)
	}
}

func handleTCP(conn net.Conn) {
	defer conn.Close()

	br := bufio.NewReader(conn)
	// Expecting: REQ <req_id> <key> <region> <send_unix_ns>\n
	line, err := br.ReadString('\n')
	if err != nil {
		return // includes the load balancer's health checks, which send nothing
	}

	parts := strings.Split(strings.TrimSpace(line), " ")
	if len(parts) >= 4 && parts[0] == "REQ" {
		srcIP := conn.RemoteAddr().String()
		if host, _, err := net.SplitHostPort(srcIP); err == nil {
			srcIP = host
		}
		fmt.Fprint(conn, handle("tcp", srcIP, parts[3], parts[2], parts[1], whoOf(parts[4:])))
	}
}

func serveUDP(addr string) {
	pc, err := net.ListenPacket("udp", addr)
	if err != nil {
		log.Fatalf("udp listen error: %v", err)
	}
	log.Printf("Listening UDP on %s", addr)

	buf := make([]byte, 2048)
	for {
		n, clientAddr, err := pc.ReadFrom(buf)
		if err != nil {
			continue
		}
		data := make([]byte, n)
		copy(data, buf[:n])
		go handleUDP(pc, clientAddr, data)
	}
}

func handleUDP(pc net.PacketConn, clientAddr net.Addr, data []byte) {
	_, src, _, payload, err := proxyline.ReadUDPProxy(data)
	if err != nil {
		return
	}
	parts := strings.Split(strings.TrimSpace(string(payload)), " ")
	if len(parts) >= 4 && parts[0] == "REQ" {
		resp := handle("udp", src.Addr().String(), parts[3], parts[2], parts[1], whoOf(parts[4:]))
		pc.WriteTo([]byte(resp), clientAddr) // back to the load balancer, which relays it
	}
}

func serveHTTP(addr string) {
	mux := http.NewServeMux()
	mux.HandleFunc("/key/", func(w http.ResponseWriter, r *http.Request) {
		key := strings.TrimPrefix(r.URL.Path, "/key/")
		srcIP := r.RemoteAddr
		if host, _, err := net.SplitHostPort(srcIP); err == nil {
			srcIP = host
		}
		q := r.URL.Query()
		fmt.Fprint(w, handle("http", srcIP, q.Get("region"), key, q.Get("req"), q.Get("who")))
	})

	ln, err := net.Listen("tcp", addr)
	if err != nil {
		log.Fatalf("http listen error: %v", err)
	}
	log.Printf("Listening HTTP on %s", addr)
	http.Serve(&proxyline.Listener{Listener: ln}, mux)
}

// stats counts one second of requests for the log summary.
type stats struct {
	mu             sync.Mutex
	n, hits        int
	queued, served time.Duration
	who            map[string]int // person, or the region for unnamed traffic
}

func (s *stats) add(who, region string, hit bool, queued, served time.Duration) {
	if who == "" {
		who = region
		if who == "" {
			who = "unnamed"
		}
	}
	s.mu.Lock()
	s.n++
	if hit {
		s.hits++
	}
	s.queued += queued
	s.served += served
	s.who[who]++
	s.mu.Unlock()
}

// logSummaries prints one line a second while there is traffic, e.g.
//
//	backend-2: 412 req/s, 97% cache hits, avg wait 0.3 ms, avg work 1.2 ms, 2/2 workers busy | Priya 100, crowd 312
func logSummaries(nworkers int) {
	idle := 0
	for range time.Tick(time.Second) {
		s := tally
		s.mu.Lock()
		n, hits, queued, served, who := s.n, s.hits, s.queued, s.served, s.who
		s.n, s.hits, s.queued, s.served, s.who = 0, 0, 0, 0, map[string]int{}
		s.mu.Unlock()
		if n == 0 {
			if idle++; idle%10 == 0 {
				log.Printf("%s: idle", serverID)
			}
			continue
		}
		idle = 0
		names := make([]string, 0, len(who))
		for k := range who {
			names = append(names, k)
		}
		sort.Slice(names, func(i, j int) bool {
			return who[names[i]] > who[names[j]] || who[names[i]] == who[names[j]] && names[i] < names[j]
		})
		var parts []string
		for i, k := range names {
			if i == 8 {
				parts = append(parts, fmt.Sprintf("+%d more", len(names)-8))
				break
			}
			parts = append(parts, fmt.Sprintf("%s %d", k, who[k]))
		}
		busy := ""
		if nworkers > 0 {
			busy = fmt.Sprintf(", %d/%d workers busy", len(workers), nworkers)
		}
		log.Printf("%s: %d req/s, %d%% cache hits, avg wait %.1f ms, avg work %.1f ms%s | %s", serverID, n, 100*hits/n,
			float64(queued.Microseconds())/1000/float64(n), float64(served.Microseconds())/1000/float64(n), busy,
			strings.Join(parts, ", "))
	}
}

// lru is a fixed-size set of keys, oldest evicted first.
type lru struct {
	mu    sync.Mutex
	size  int
	order *list.List
	items map[string]*list.Element
}

func newLRU(size int) *lru {
	return &lru{size: size, order: list.New(), items: map[string]*list.Element{}}
}

// touch reports whether key was cached and makes it the most recent entry.
func (c *lru) touch(key string) bool {
	if c.size <= 0 {
		return false
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if e, ok := c.items[key]; ok {
		c.order.MoveToFront(e)
		return true
	}
	c.items[key] = c.order.PushFront(key)
	if c.order.Len() > c.size {
		old := c.order.Back()
		c.order.Remove(old)
		delete(c.items, old.Value.(string))
	}
	return false
}
