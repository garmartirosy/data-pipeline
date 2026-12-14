# Goal Timeline Datasets

Saves the data behind the goal timeline as static CSV files, one per dataset.

The goal timeline ([localsite/timeline/embed.js](https://github.com/ModelEarth/localsite/blob/main/timeline/embed.js), shown at the top of each goal page) lists its datasets in a Google Sheet, one tab per goal, and fetches their values live from [Google Data Commons](https://datacommons.org). [goal_timelines.py](goal_timelines.py) reads the same tabs, pulls every country's values for each dataset, and saves them in [community-timelines](https://github.com/ModelEarth/community-timelines), in folders named after the tabs.

## Output

```
community-timelines/goals/
  emissions/  health/  jobs/  economy/  biodiversity/  water/  population/
    datasets.csv                       one row per dataset on the tab
    country/
      sdg_SH_H2O_SAFE.URBANISATION--U.csv   one file per dataset
```

A dataset file has one row per country and date. It uses the first source Data Commons lists for each country, as the timeline does:

```
place,name,date,value
country/AFG,Afghanistan,2000,21.27858
```

`datasets.csv` lists the tab's datasets with their title (from the sheet), file, row and place counts, first and last dates, the sheet's DataType, the Data Commons unit and source, and a status: `ok`, `no data` (Data Commons has no country values) or `error: ...`.

The file name is the DCID with `/` and other characters a file name can't hold replaced by `_`.

## Run it

From the admin page: start the Flask server ("start pipeline" in [AGENTS.md](../../AGENTS.md)), open `/data-pipeline/admin/`, choose **Goal Timeline Datasets** and Run.

From a terminal, in `data-pipeline/timelines/goals`:

```bash
python goal_timelines.py --list                # each tab's country datasets; no key, no downloads
python goal_timelines.py --tabs water          # one or more tabs, comma-separated
python goal_timelines.py                       # all seven tabs (about 180 datasets, roughly 15 minutes)
```

Only Python's standard library is used. A file is rewritten only when its data changed, so a rerun with no new data leaves no git changes in community-timelines.

**Needs** `localsite` and `community-timelines` cloned beside `data-pipeline` in the webroot (or `--out` to save elsewhere).

**Data Commons key:** the `DC_API_KEY` environment variable when it is set; otherwise the key the timeline already uses, read from `localsite/js/earthscape.js`. The script never prints or saves the key.

## Which rows are pulled

The same rows the timeline offers: those with a DCID and a Title whose Scope includes `Country` (several scopes can be listed, comma-separated). The sheet tab URLs are listed in `TABS` at the top of the script and must stay in step with `updateDcidSelectFromSheet()` in `localsite/js/earthscape.js`.

## Next

- States and counties: add an entry to `SCOPE_EXPRESSIONS` and a `--scope` value.
- Let the timeline read these files instead of calling Data Commons on each visit.
