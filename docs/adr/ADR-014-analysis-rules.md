# ADR-014: Rules for staging, attribution, anomalies and insights

## Context
The analysis steps contained rules that were wrong by construction, whatever the data. The first is a good example. Personal calibration set the awake threshold to the 75th percentile of the sleeper's own movement, so a quarter of every night was awake by definition.

## Decision

**Calibration.** Calm is below the sleeper's median movement. Awake is above P75 + IQR, which is unusual for this sleeper. Example: with quartiles 0.04, 0.06 and 0.10, awake starts at 0.10 + (0.10 - 0.04) = 0.16. Both stay within a factor of two of the defaults.

**Sleep onset and lying awake.** Sleep starts at the first sleep that lasts five minutes. A 2.5-minute median of movement above 0.8 of the awake threshold also counts as awake, because someone lying awake moves often rather than strongly.

**Duration.** Sleep duration is time asleep when stages exist, not time in bed.

**Attribution.** A factor contributes 100 x weight x share x (subscore - 0.75) points. The sign follows from the number, so "helped" and "hurt" cannot contradict the text. A value inside its stated target never counts against the night: temperature costs nothing between 18 and 20 °C, and CO2 passes 0.75 at 1000 ppm.

**Anomalies.** A night is compared with earlier nights and never with itself. From 7 nights, a robust z-score above 3.5 per score flags it. From 60 nights, an Isolation Forest also looks for unusual combinations. The forest is fitted on demand, which is cheap at this size, so there is no model file to go stale.

**Insights.** Evening habits and bedroom conditions are rank-correlated with the following night, from 14 paired nights. Only correlations of at least 0.3 that survive a 10% false discovery rate are shown. Pairs where the factor is itself part of the score are left out.

## Consequences
- The staging values were chosen on simulated nights with a known truth, where they reduced the sleep onset error from 4.4 to 1.1 minutes. They still have to be checked on real nights.
- The REM estimate and the possible-apnea count remain rough indications. The snoring-pause detector looks for silence between snores and is not a medical measurement.
- Insights are associations in one person's data. An experiment, such as alternating weeks, is needed to show a cause.
