package proxyline

import (
	"bufio"
	"bytes"
	"fmt"
	"net"
	"net/netip"
	"strings"
	"sync"
	"time"
)

// Format creates a PROXY v1 header line. proto is "TCP4", "TCP6", "UDP4", "UDP6".
func Format(proto string, src, dst netip.AddrPort) string {
	return fmt.Sprintf("PROXY %s %s %s %d %d\r\n", proto, src.Addr().String(), dst.Addr().String(), src.Port(), dst.Port())
}

// Parse parses a PROXY v1 header line.
func Parse(line string) (proto string, src, dst netip.AddrPort, err error) {
	line = strings.TrimSuffix(line, "\r\n")
	parts := strings.Split(line, " ")
	if len(parts) != 6 || parts[0] != "PROXY" {
		return "", netip.AddrPort{}, netip.AddrPort{}, fmt.Errorf("invalid PROXY line")
	}
	proto = parts[1]

	srcAddr, err := netip.ParseAddr(parts[2])
	if err != nil {
		return "", netip.AddrPort{}, netip.AddrPort{}, fmt.Errorf("invalid src IP: %v", err)
	}
	dstAddr, err := netip.ParseAddr(parts[3])
	if err != nil {
		return "", netip.AddrPort{}, netip.AddrPort{}, fmt.Errorf("invalid dst IP: %v", err)
	}

	var sport, dport uint16
	if _, err := fmt.Sscanf(parts[4], "%d", &sport); err != nil {
		return "", netip.AddrPort{}, netip.AddrPort{}, fmt.Errorf("invalid src port: %v", err)
	}
	if _, err := fmt.Sscanf(parts[5], "%d", &dport); err != nil {
		return "", netip.AddrPort{}, netip.AddrPort{}, fmt.Errorf("invalid dst port: %v", err)
	}

	src = netip.AddrPortFrom(srcAddr, sport)
	dst = netip.AddrPortFrom(dstAddr, dport)
	return proto, src, dst, nil
}

// HeaderTimeout is how long a new connection gets to send its PROXY line.
var HeaderTimeout = 2 * time.Second

// ReadHeader reads and parses the PROXY line at the start of conn. The
// returned reader holds anything the client sent after the line, so callers
// must keep reading from it rather than from conn.
func ReadHeader(conn net.Conn) (line string, src netip.AddrPort, br *bufio.Reader, err error) {
	br = bufio.NewReader(conn)
	conn.SetReadDeadline(time.Now().Add(HeaderTimeout))
	line, err = br.ReadString('\n')
	conn.SetReadDeadline(time.Time{})
	if err != nil {
		return "", netip.AddrPort{}, nil, fmt.Errorf("failed to read PROXY line: %v", err)
	}
	_, src, _, err = Parse(line)
	if err != nil {
		return "", netip.AddrPort{}, nil, err
	}
	return line, src, br, nil
}

// Listener wraps a net.Listener so that connections report the client
// address from their PROXY line. The line is read on first use, inside the
// connection's own goroutine, so one slow or broken client can't stall
// Accept for everyone else.
type Listener struct {
	net.Listener
}

func (l *Listener) Accept() (net.Conn, error) {
	conn, err := l.Listener.Accept()
	if err != nil {
		return nil, err
	}
	return &proxyConn{Conn: conn}, nil
}

type proxyConn struct {
	net.Conn
	once sync.Once
	r    *bufio.Reader
	src  net.Addr
	err  error
}

func (c *proxyConn) init() {
	c.once.Do(func() {
		_, src, br, err := ReadHeader(c.Conn)
		if err != nil {
			c.err = err
			c.Conn.Close()
			return
		}
		c.r = br
		c.src = net.UDPAddrFromAddrPort(src) // UDPAddr is just a handy net.Addr for an IP and port
	})
}

func (c *proxyConn) Read(b []byte) (int, error) {
	c.init()
	if c.err != nil {
		return 0, c.err
	}
	return c.r.Read(b)
}

func (c *proxyConn) RemoteAddr() net.Addr {
	c.init()
	if c.src == nil {
		return c.Conn.RemoteAddr()
	}
	return c.src
}

func ReadUDPProxy(data []byte) (proto string, src, dst netip.AddrPort, payload []byte, err error) {
	idx := bytes.Index(data, []byte("\r\n"))
	if idx == -1 {
		return "", netip.AddrPort{}, netip.AddrPort{}, nil, fmt.Errorf("no PROXY line found")
	}
	line := string(data[:idx+2])
	proto, src, dst, err = Parse(line)
	if err != nil {
		return "", netip.AddrPort{}, netip.AddrPort{}, nil, err
	}
	return proto, src, dst, data[idx+2:], nil
}
