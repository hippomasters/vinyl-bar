"""Development entry: python3 -m vinyl_bar.panel [panel|toggle]"""

import sys

from vinyl_bar.panel import run

raise SystemExit(run(sys.argv[1:]))
