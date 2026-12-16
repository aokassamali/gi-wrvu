# Catalog

The catalog is the medical content of the app: which things a GI physician does, and which procedure code each one maps to. It is supplied by the maintainer and reviewed by a hospital coding team. Code never invents or edits these mappings.

The files hold code numbers and the maintainer's own short labels. They contain no code descriptions from the AMA code set.

## Files

| File | What it holds |
| --- | --- |
| `actions.csv` | One row per action and variant, with its code, unit rule, what it absorbs, and how well sourced it is |
| `aliases.csv` | The words and phrases that mean each action, by procedure context |

## `actions.csv` columns

| Column | Meaning |
| --- | --- |
| `action_id` | Stable name for one thing she does |
| `family` | ercp, eus, egd, colon, sig, imaging, sedation or unlisted |
| `label` | Plain-language description, written for this project |
| `variant_attr`, `variant_value` | When one action maps to different codes, the attribute that decides (scope, extent, ducts, site, technique, type, payer, risk) and its value. Blank when the action has one code. |
| `code` | Procedure code. Blank when no code is known yet. |
| `modifier` | A modifier that always goes with this code (for example 26 on image interpretation) |
| `units_rule` | `one` (one unit however many times), `per_stent`, `per_duct`, `per_site`, `addon` (needs a primary code), `first_15_min`, `each_extra_15_min`, `none` |
| `absorbs` | Actions this one includes, as `action_id@scope`. Scope is `same_duct`, `same_lesion` or `always`. |
| `flag` | A flag the row always raises: `needs:` (she must resolve it) or `check:` (she should look) |
| `status` | How well sourced the row is. See below. |
| `source` | Where the mapping came from. See below. |
| `comparator` | For unlisted codes, the suggested comparison code |
| `notes` | Reporting notes and open points |

## Status values

| Status | Meaning | Shown to her as |
| --- | --- | --- |
| `confirmed` | She confirmed it in writing | Check, until the coding team reviews |
| `sheet` | Taken directly from a society coding sheet, the 2027 society update, the Medicare coding manual or a society toolkit | Check, until the coding team reviews |
| `lead` | A plausible lead from her notes or a vendor guide, not yet verified | Check |
| `disputed` | She and the code-set rule disagree; held for the coding team | Check, with the reason |
| `open` | She has not answered, or has not chosen | Needs her |
| `unsourced` | From the maintainer's memory, with no document in hand | Needs her |

No row is marked reviewed by the coding team yet. A `reviewed` column is added when that review happens.

## Source tags

| Tag | Source |
| --- | --- |
| `ASGE-ERCP-2026`, `ASGE-EUS-2026`, `ASGE-EGD-2026`, `ASGE-ESO-2026`, `ASGE-COL-2026` | ASGE 2026 procedure coding sheets |
| `TRI-2027` | 2027 GI Coding Update from ACG, AGA and ASGE |
| `NCCI-CH6-2027` | Medicare correct-coding policy manual, chapter 6, 2027 |
| `ASGE-UNLISTED-GEN`, `ASGE-UNLISTED-DEN` | ASGE unlisted code toolkits (general, pancreatic necrosectomy) |
| `BSC-AXIOS-2023`, `BSC-ELS-2024` | Boston Scientific coding quick references (older editions) |
| `CPT-NOTE-WEB`, `CPT-DEF-WEB` | Code-set instructions and definitions as quoted by coding references found online |
| `MD-2026-12-15` | The physician's written answers of 15 Dec 2026 |
| `MEMORY` | Maintainer's recollection, unverified |

## `aliases.csv` columns

| Column | Meaning |
| --- | --- |
| `context` | Procedure context the phrase applies in: ercp, eus, egd, colon, sig or any |
| `pattern` | Lower-case word or phrase as she writes it |
| `action_id` | The action it means, or a special id |
| `sets` | Attributes the phrase implies, as `name=value` |
| `flag` | A flag this phrase raises |
| `notes` | Why the flag is there |

Special ids: `_indication` (the reason for the procedure; stored, not coded), `_ignore` (noise), `_included` (part of another service; no code of its own), `_incomplete` (a reduced or discontinued exam).

The same word can mean different actions in different contexts, so a pattern is unique only within its context. The longest matching pattern wins.

## Questions for the coding team

1. Is 43262 ever reported with 43274 when both are in the same duct? The catalog absorbs it.
2. For her own ERCP image interpretation, is 74330 used on every case, or 74328, 74329 and 74330 by the ducts imaged? The catalog chooses by duct.
3. When a necrosectomy (unlisted 48999) follows a drainage in the same session, is 43240 also reported?
4. Which codes apply to EUS-guided drainage of the liver ducts, bile duct, gallbladder and pancreatic duct, to the access stage of EDGE, and to portal pressure measurement? The catalog holds placeholders.
5. Which coding does the hospital want for ampullectomy: snare, mucosal resection or unlisted?
6. Where does modifier 51 go when a separate-service modifier is already on the line?
7. Are the flexible sigmoidoscopy rows marked `unsourced` correct?
8. How does the hospital credit work RVUs for unlisted codes?

## Changing the catalog

Edit the CSV files, keep one row per action and variant, and run the catalog validation command. Every change to a mapping should cite a source in the `source` column.
