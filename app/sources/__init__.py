"""Museum adapters. Each exposes NAME and LABEL, plus either pages() yielding lists of
raw works, or, when INCREMENTAL, ids() and fetch() for one work at a time."""
from . import aic, cleveland, met, rijks

SOURCES = {m.NAME: m for m in (cleveland, aic, met, rijks)}
