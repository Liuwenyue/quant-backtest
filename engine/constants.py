"""Frozen rule set taken from HANDOVER.md.

These values are the precommitted v2 rules. They are not a search over
the bundled Yahoo sample, and they are not comparable to the vectorbt
prefilter result.
"""

# Signal
THRESH_FLOOR = 0.004
ATR_MULTIPLE = 1.5
VOLUME_MULTIPLE = 1.2
ATR_WINDOW = 14
MOM_WINDOW = 15
VOL_SMA_WINDOW = 20

# Position
STOP = 0.005
TARGET = 0.01
HOLD_BARS = 15
MAX_COMPLETED_TRADES_PER_DAY = 3
SIGNAL_START = "10:00"
SIGNAL_END_REGULAR = "15:30"

# A session whose last bar is earlier than this is an early close.
# The signal window then ends EARLY_CLOSE_BUFFER_MIN minutes before that bar.
EARLY_CLOSE_LAST_BEFORE = "15:45"
EARLY_CLOSE_BUFFER_MIN = 30

# Cleaning. The multiple is the one already used by v3_clean.py.
# The change is when the median is known, not a new multiple.
CAP_MULTIPLE = 5.0
SPIKE_JUMP = 0.05
SPIKE_REVERT_FRACTION = 0.80
SPIKE_VOLUME_MULTIPLE = 3.0

# One-way commissions. The grid is a sensitivity, not a search for a better backtest.
COST_PER_SIDE = 0.0003
COST_GRID = (0.0003, 0.0005, 0.0010)

# Borrow is disabled. Reported nets use the commission grid only.
# A non-zero value is rejected so a financing assumption cannot slip into results.
BORROW_ANNUAL = 0.0

# Evaluation buckets for a completed session. Not an entry filter.
REGIME_UP = 0.01
REGIME_DOWN = -0.01
TRAIN_SESSIONS = 10

# Truncation residuals must be exactly 0. engine/lookahead.py documents the
# only exception: the isolated-spike bar when the cut removes its confirming
# close. This is not an economic tolerance band.
LOOKAHEAD_ATOL = 0.0

# Slippage and spread stress, fixed before any result on this sample is read.
# The tick is the Reg NMS increment for prices at or above $1, not a fit to
# these bars. Tick tiers move the entry and the exit against the position.
# Spread tiers charge half the spread against the position on each fill.
TICK_SIZE = 0.01
STRESS_TICKS = (0, 1, 2)
STRESS_SPREADS = (0.01, 0.05)

# Historical blackout written down before the clean rerun (HANDOVER.md).
# 2026-11-17 is NVDA earnings after the close. Keeping it here reproduces
# the bundled blackout file. It does not by itself remove that regular session
# from the corrected evaluation calendar below.
ORIGINAL_BLACKOUT = frozenset(
    {
        "2026-11-06",  # NFP
        "2026-11-10",  # CPI
        "2026-11-13",  # PPI
        "2026-11-17",  # NVDA earnings after the close
        "2026-11-18",  # FOMC minutes
        "2026-11-25",  # PCE and second GDP
    }
)

# Corrected precommitted calendar: a post-close print does not black out
# the regular session that already happened.
SESSION_BLACKOUT = ORIGINAL_BLACKOUT - {"2026-11-17"}
