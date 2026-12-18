"""Precommitted holdout boundaries for the corrected minute replay."""

from dataclasses import replace

import pandas as pd
import pytest

from engine.evaluate import FROZEN_V1, purge_trades


def test_purge_requires_the_record_even_for_an_empty_book():
    with pytest.raises(ValueError, match="precommitted"):
        purge_trades(pd.DataFrame(), 100)
    with pytest.raises(ValueError, match="at least 20"):
        purge_trades(pd.DataFrame(), 100, replace(FROZEN_V1, embargo_bars=19))
    with pytest.raises(ValueError, match="frozen-rules-v1"):
        purge_trades(pd.DataFrame(), 100, replace(FROZEN_V1, step_sessions=1))


def test_purge_respects_half_open_embargo_and_crossing_labels():
    # Split at 100. Embargo spans [80, 120). A signal at 119 still looks
    # back into train. An exit at 101 carries a train label into test.
    trades = pd.DataFrame({
        "signal_idx": [70, 75, 95, 100, 119, 120],
        "exit_idx":   [79, 80, 101, 110, 123, 130],
    })
    train, test = purge_trades(trades, 100, FROZEN_V1)
    assert train.signal_idx.tolist() == [70]
    assert test.signal_idx.tolist() == [120]
