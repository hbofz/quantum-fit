# A seven-stock portfolio from the ten holdings

## Recommendation

Hold seven of the ten stocks: Microsoft, Johnson & Johnson, Exxon Mobil, JPMorgan Chase, Procter & Gamble,
Caterpillar and NextEra Energy. The portfolio's expected annual return is 12.9% at a volatility of 13.4%, against
14.1% at 17.8% for the current equal-weight book.

## How the holdings were chosen

Two holdings whose daily returns moved together with a correlation above 0.6 over 2021 to 2025 were treated as
substitutes, so at most one of each such pair could be kept. Among the sets that respect every pair, the one with
the highest total Sharpe ratio was chosen. Apple and Nvidia were dropped because each moves closely with Microsoft,
and Coca-Cola because it moves closely with Procter & Gamble.

The weights were then set by a classical mean-variance optimisation with a 20% cap on any one holding.

## What the quantum run showed

The selection step is a weighted maximum independent set on ten nodes, which a neutral-atom machine can sample. The
local exact emulator found the same seven-stock set as the classical solver in 312 of 500 shots. The weights were
applied through local detuning, which the emulator supports and no current Pasqal QPU offers.

## Caveats

The price history covers five years and includes the 2022 drawdown. Correlations change, and the selection should be
reviewed each quarter.
