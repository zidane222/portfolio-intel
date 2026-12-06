# Reconciliation metrics (KAN-55, PR 1)

Owner: data-scientist. Status: definition for recon_v2 (flag default off). Applies to every job that reports these numbers.

## 1. House trade match rate

Official House Clerk filings are the source of truth. FMP is a cross-check and gap fill, never an override.

**Definition.** `match_rate = matched / (matched + only_ours + only_fmp)`, computed on the union of in-scope trades.

- **Key:** (member, ticker, transaction date, type, amount band), each normalized as in section 2.
- **In scope:** trades on filings whose Clerk posting date is on or after the oldest FMP `disclosureDate` in the pull, and on or before the run date. Both sides use the Clerk posting date (not our signature date) for this test, so a filing cannot be in scope on one side only.
- **matched:** one official trade paired one to one with one FMP trade on the full key. Duplicates pair by count: two identical official rows and one FMP row give 1 matched plus 1 only_ours.
- **only_ours:** in-scope official trade with no FMP partner. Counts in the denominator. It is not an error on our side; it can mean FMP lags.
- **only_fmp:** in-scope FMP trade with no official partner. Counts in the denominator. Each gets a cause (section 5). An only_fmp row from a scanned paper filing may be used as gap fill with source label `fmp_fill`, but it still counts as only_fmp here.
- **Logged, not counted:** for each matched pair, raw differences in owner (SP/JT/DC), filing date, asset description and exact amount text are written to the reconciliation log. They never change the match result.
- Report with the period, both in-scope counts, and the three numerators. Example: "House, filings posted 2026-10-16 to 2026-11-07: 83 matched of 101 (84 official, 100 FMP)."

## 2. Normalization rules

Raw values are kept. Normalized values are used only for the key.

**Member name.** NFKD then ASCII fold, lower case, collapse spaces. Strip titles and suffixes: `hon.`, `hon..` (Clerk search output), `rep.`, `representative`, `sen.`, `dr.`, `mr.`, `mrs.`, `ms.`, `jr`, `sr`, `ii`, `iii`, `iv`. Accept both "Last, First Middle" (Clerk and our rows) and "First Last" order; FMP gives `lastName` and `firstName` separately. Key = last name plus first initial, e.g. `salazar_m`. Hyphenated and compound last names keep all parts (`salazar` vs `salazar-x` are different). Nicknames: map the first name through a small table before taking the initial (`bill`/`william`, `bob`/`robert`, `dick`/`richard`, `jim`/`james`, `chuck`/`charles`, `ted`/`edward`, `mike`/`michael`, `pete`/`peter`) so a nickname never changes the initial. If two current members share the key, add the state.

**Ticker.** Strip, upper case. Remove exchange prefixes and suffixes (`NYSE:`, `NASDAQ:`, `NYSEARCA:`, `.US`, `:US`). Write class separators `-`, `/`, space as `.` (`BRK-B`, `BRK/B` to `BRK.B`), then fold share-class groups to one canonical symbol using `SAME_COMPANY` in `scripts/senate_fmp.py` (GOOG/GOOGL, BRK.A/BRK.B and others). Fix OCR `0` read as `O` only for OCR rows, as `house_ptr.py` already does. Blank, `--`, `N/A` or a symbol on the SKIP list mean no ticker. With no ticker, the ticker slot of the key becomes `name:` plus the first three distinctive words of the asset name (`_company_words` in `senate_fmp.py`), on both sides.

**Dates.** Output ISO `YYYY-MM-DD`. Accept ISO, ISO datetime (take the first 10 characters, as FMP sends), and `MM/DD/YYYY` (Clerk). OCR dates also come as `M/D/YY` or with `-` or `.` separators: accept two-digit years as 20YY. A date that does not parse, or is after the filing date, is no date: the trade cannot match and is logged as a parse issue. No date tolerance in the key; near dates are a logged difference on an unmatched pair candidate, not a match.

**Type.** Map to one letter:
- `P`, `Purchase` to `P`
- `S`, `Sale`, `Sale (Full)`, `S (partial)`, `Partial Sale`, `Sale (Partial)` to `S`
- `E`, `Exchange` to `E`
- anything else is no type and cannot match.

Partial sale equals sale in the key. Reason: both are disposals of the same asset on the same date, the Clerk form uses one column with an optional "(partial)" mark, and FMP labels the split inconsistently. Counting the split would turn a labeling difference into a miss. The partial flag is logged per pair.

**Amount band.** Map to the standard House bands: `1K-15K`, `15K-50K`, `50K-100K`, `100K-250K`, `250K-500K`, `500K-1M`, `1M-5M`, `5M-25M`, `25M-50M`, `50M+`. Steps:
1. Remove ticker and asset codes such as `(NVDA)` and `[ST]` (as `make_trade` does), the owner labels `SP`, `JT`, `DC`, `Spouse`, `Joint`, `Dependent Child`, and the words `Spouse/DC Over $1,000,000`.
2. Match `$a - $b` (any spaces or dash) and use the lower bound to pick the band. A lone lower bound (text cut by a line break, already handled by `RANGES` in `house_ptr.py`) maps the same way.
3. `Over $50,000,000`, `$50,000,001 +`, `$50,000,001 - ` and `>$50M` all map to `50M+`.
4. `Spouse/DC Over $1,000,000` with no range is no band (it is a flag, not a range) and cannot match. Log it.
5. FMP amounts are already range text and go through the same function.

## 3. Targets and what is reported

| Metric | Target | Counted in House target |
|---|---|---|
| House trade match rate (section 1) | 99% (owner, 2026-12-06; was 95%) | Yes |
| House filing completeness = parsed filings / official filings, per filing month | reported, no target in PR 1 | No |
| Senate `fmp_fill` rows (FMP sourced, official site not read) | reported as a count | No |
| Late filings (trade to filing over 45 days) | reported | No |

The 86.1% is filing completeness (457 of 531 House filings, 2025-11-07 to 2026-11-07). It is not a match rate.

## 4. Re-computed baseline

Source: run 42355681328, 2026-11-07, job log only. Row-level output is not downloadable here, so the new key could not be applied to rows. What the aggregates support:

- In scope: filings posted 2026-10-16 to 2026-11-07. Official 84 trades, FMP 100. Paired 83, only_ours 1, only_fmp 17. Union = 83 + 1 + 17 = 101.
- Union-basis figure: 83 / 101 = **82.2%**.
- The script printed 0.832. That is `trade_completeness = (both + only_ours) / union = 84 / 101`, our coverage of the union, not a match rate (`recon_baseline_ref.py`, line 392).
- The old pairing was looser than the new key: it allowed type differences and dates within 7 days, and its "both" did not require the amount to agree. Of the 83 pairs, 2 differed on normalized amount (normalized pair agreement 0.976 = 81 / 83). If those 2 stay different after band mapping, the figure under the new key is 81 / 101 = **80.2%**. Pairs matched only by the 7 day or type passes would also fall out; the log does not say how many.
- Owner and filing date were in the old match fields. Under the new method they are logged only, so they do not lower the figure.

**Baseline sentence:** 86.1% does not hold as a match rate; it is House filing completeness. The comparable trade match figure is about 80 to 82% on a 101-trade union (100 FMP trades, filings posted 2026-10-16 to 2026-11-07), and the qa dry run will give the first figure under this method.

Limit: 100 FMP rows is the whole free-plan page, about three weeks of House filings. One wrong pair moves the rate by about 1 point.

## 5. Causes of the 17 only_fmp rows, ranked

From the 17 samples in the log (all 17 are listed). The script put 13 in "other", which only means the filing was parsed and the row still did not pair.

1. **Boundary and lag, 7 rows (inference).** 4 Taylor rows filed 2026-10-16, the first day of the FMP window; our scope test used a different filing date, so these filings may have been out of our scope. 3 rows (Salazar 2, Wagner 1) were filed 2026-11-03 to 11-05, close to the run date, and may not have been in our index yet. Fix: one scope date on both sides (section 1) and exclude filings posted in the last 2 days.
2. **Scanned paper, 4 rows (McCaul, filed 2026-10-16).** True official gap. Fix: OCR path or labeled `fmp_fill`. These stay only_fmp.
3. **Rows missed inside parsed filings, about 4 rows (Sessions SBUX and TJX, Taylor MPC, one of the Taylor 10-30 rows).** Same member and filing, other rows matched. Likely multi-line rows or page breaks in the PDF table. Fix: parser review on these filings.
4. **No ticker, 2 rows (Wagner 2026-10-20, Taylor 2026-10-15).** The old exact pass skipped blank tickers and name matching failed. Fix: asset-name key (section 2).
5. **Duplicate rows, 2 rows (Fields NVDA 2026-10-01, twice).** FMP has two identical rows; we may have one row or none. Fix: pair by count (section 1) and check the filing for two lots.

Counts overlap where one row fits two causes (the Taylor no-ticker row is also on the boundary date); each row is listed once above by its most likely cause. Not measurable without rows: which only_fmp rows a scope fix alone would clear.

## 6. Limits

- No row-level data in this sandbox; section 4 and 5 use the job log only.
- Owner is not compared: `house_ptr.py` drops SP/JT/DC. Logging it per pair needs a parser change (server).
- FMP free plan serves one page; the in-scope window is short and moves each run.

## Hand-off

Build items go to architect as a proposal: shared scope date, asset-name key, count-based pairing, band mapper, partial-sale log field. qa dry run reports the first match rate under this method.

## Scope update 2026-12-06 (after dry run 47649446541)

- The FMP free plan serves only its newest page. An official trade counts toward the match rate only when FMP holds a House filing for the same member posted 0 to 14 days after the official signature date, inside the window. The signature date is never used as a stand-in posting date for scope. The FMP set is the saved copy house_fmp_last.json plus the live page.
- FMP filing coverage (covered official filings / official filings in the window) is reported as its own figure, filing_coverage_fmp. It is not part of the House target.
- The daily job saves each FMP House page, so coverage grows each day after merge. History before 2026-12-06 cannot be recovered on the free plan.
- First dry run under the old scope: 8.5% (19 of 223). That number reflects missing FMP pages, not House data quality.

## Target change 2026-12-06

- The owner raised the House trade match rate target from 95% to 99%. It is set in scripts/recon.py (TARGET, override with env RECON_TARGET).
- What 99% needs: a full FMP side for each scored filing. The free plan's single page cannot give that today. The daily saved copy (house_fmp_last.json) plus a per-filing row-count scope are the path. Re-measure after about 14 days of saved pages.
