#!/usr/bin/python3 -BEs

import os
import sys

from smeni_layout.__main__ import main

os.environ["SMENI_LAYOUT_LAUNCHER"] = os.path.abspath(sys.argv[0])
raise SystemExit(main())
