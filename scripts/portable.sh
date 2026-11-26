# Helpers that behave the same with GNU tools (Linux) and BSD tools (macOS).
# Sourced by the run scripts; not meant to be run on its own.

# now_ms prints the Unix time in milliseconds. GNU date understands %3N;
# BSD date prints a literal "3N" and busybox drops it, so anything that is
# not 13 digits falls back to perl (macOS ships it) or python3.
now_ms() {
	local t
	t=$(date +%s%3N)
	case $t in
	[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]) echo "$t" ;;
	*) perl -MTime::HiRes=time -e 'printf "%d\n", time * 1000' 2> /dev/null ||
		python3 -c 'import time; print(int(time.time() * 1000))' ;;
	esac
}

# epoch_at HH:MM prints the Unix time of HH:MM today.
epoch_at() {
	date -d "$1" +%s 2> /dev/null || date -j -f "%H:%M:%S" "$1:00" +%s
}
