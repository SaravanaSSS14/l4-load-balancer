package proxyline

import (
	"bufio"
	"net"
	"net/netip"
	"testing"
	"time"
)

func TestFormatAndParse(t *testing.T) {
	src := netip.MustParseAddrPort("10.10.3.7:51234")
	dst := netip.MustParseAddrPort("10.20.0.10:9000")
	line := Format("TCP4", src, dst)

	expected := "PROXY TCP4 10.10.3.7 10.20.0.10 51234 9000\r\n"
	if line != expected {
		t.Fatalf("expected %q, got %q", expected, line)
	}

	proto, psrc, pdst, err := Parse(line)
	if err != nil {
		t.Fatal(err)
	}
	if proto != "TCP4" || psrc != src || pdst != dst {
		t.Fatalf("parse failed: %s %v %v", proto, psrc, pdst)
	}
}

// A client that never sends its PROXY line must not block the next one.
func TestListenerSlowClientDoesNotBlock(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	pln := &Listener{Listener: ln}
	defer pln.Close()

	got := make(chan string, 1)
	go func() {
		for {
			conn, err := pln.Accept()
			if err != nil {
				return
			}
			go func(c net.Conn) {
				defer c.Close()
				line, err := bufio.NewReader(c).ReadString('\n')
				if err == nil {
					got <- c.RemoteAddr().String() + " " + line
				}
			}(conn)
		}
	}()

	idle, err := net.Dial("tcp", ln.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer idle.Close()

	c, err := net.Dial("tcp", ln.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	c.Write([]byte("PROXY TCP4 10.10.1.5 10.20.0.10 4000 9000\r\nhello\n"))

	select {
	case s := <-got:
		if s != "10.10.1.5:4000 hello\n" {
			t.Fatalf("unexpected: %q", s)
		}
	case <-time.After(time.Second):
		t.Fatal("second client was blocked by the idle one")
	}
}
