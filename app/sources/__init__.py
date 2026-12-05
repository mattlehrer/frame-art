"""Museum adapters. Each exposes NAME, LABEL and pages() yielding lists of raw works."""
from . import aic, cleveland

SOURCES = {m.NAME: m for m in (cleveland, aic)}
