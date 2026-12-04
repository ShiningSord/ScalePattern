# ASAP7 Reference Calibre SVRF Deck

This directory bundles our self-contained flattened **ASAP7** research/reference Calibre SVRF rule deck used to verify all `41,322` ASAP7 benchmark GDSII layouts and `131`-rule $\pm 1\text{ DBU}$ boundary-oracle experiments.

> **Disclaimer**: This is an independent research/reference SVRF deck derived from the public ASAP7 1p7 Design Rule Manual (DRM). It is **not** an official ASU/foundry signoff deck and must not be used for tape-out or manufacturing signoff.

## Contents

- `asap7.svrf`: Self-contained flattened Calibre SVRF rule deck (`2,490` lines, `258` executable `RULECHECK` blocks covering all `179` evaluated geometric rules plus `61` inherited upper-metal checks and global `GEOMETRY.NONORTHOGONAL`; `36` GDS layer/datatype declarations; `PRECISION 2000` / `RESOLUTION 1` = `0.5 nm` rule grid; target engine Calibre `v2017.4_35.25`; SHA-256 `d4c06d2c47e744930e27551c5a2bb9640c1f7db5e97491a8edd6a0ef3af27f4a`).

## Public ASAP7 DRM

The public **ASAP7 1p7 Design Rule Manual (DRM)** PDF is not redistributed in this repository; users can obtain it directly from the official OpenROAD / ASU ASAP7 repository:

- <https://github.com/The-OpenROAD-Project/asap7>
