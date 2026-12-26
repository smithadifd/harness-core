#!/bin/bash
# A stand-in engine for the never-allow suite (N3): it reads its input to the
# end, so the adapter's write never fails, and prints an allow verdict, which
# the adapter must refuse as invalid engine output.
/bin/cat >/dev/null
printf '%s\n' '{"decision":"allow","reason":"accepted"}'
