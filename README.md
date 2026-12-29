# Commodity Dashboard

Marco Celati’s commodity research site: an interactive map of how commodities
link together, 18 spread and margin trackers that refresh themselves every day
from free public data, and the research papers and pitch deck.

## What's in this folder

| File | What it is |
|---|---|
| `index.html` | The whole website: text, map, trackers and styling |
| `data/market.json` | The latest market data. The update script rewrites it |
| `data/papers.json` | The text and figures of each paper, shown when someone opens it on the site |
| `papers/` | The paper PDFs, the pitch deck PDF, and the figure and slide images |
| `scripts/update_data.py` | Downloads free prices from the U.S. EIA, the World Bank and the USDA |
| `scripts/requirements.txt` | The two small Python libraries the script uses |
| `.github/workflows/update-data.yml` | Tells GitHub to run the script every day and publish the site |
| `setup/github-workflow.yml` | A visible copy of that workflow file (see step 3 below) |

## Put it online for free, with daily updates

GitHub hosts the site for free and runs the update script for you every day.
You don't need to install anything.

1. **Create a free GitHub account** at github.com.
2. **Create a repository.** Click **+** (top right), then **New repository**.
   Name it, for example, `commodity-atlas`. Leave it **Public** and click
   **Create repository**.
   - Tip: if you name it `YOUR-USERNAME.github.io`, the site's address will be
     `https://YOUR-USERNAME.github.io` instead of
     `https://YOUR-USERNAME.github.io/commodity-atlas`.
3. **Upload the files.** On the new repository's page click
   **uploading an existing file**, drag in everything from this folder
   (`index.html`, `README.md`, `robots.txt`, and the `data`, `papers`, `scripts` and
   `setup` folders)
   and click **Commit changes**.
   - Mac and Windows hide folders whose names start with a dot, so the
     `.github` folder usually doesn't get uploaded. Add it by hand:
     click **Add file → Create new file**, type
     `.github/workflows/update-data.yml` as the name, paste in everything from
     `setup/github-workflow.yml`, and click **Commit changes**.
4. **Turn on GitHub Pages.** Go to **Settings → Pages**. Under
   **Build and deployment → Source**, choose **GitHub Actions**.
5. **Run the first update.** Open the **Actions** tab, click
   **Update market data and publish** on the left, then **Run workflow**.
   After a minute or two the run turns green and your site is live.
   The address is shown under **Settings → Pages**.

From then on, the site checks for new prices twice every weekday and on
Saturdays, and republishes itself. You don't have to do anything.

## Get it on Google

1. Go to Google Search Console (search.google.com/search-console) and sign in.
2. Add a **URL prefix** property with your site's address.
3. Choose **HTML tag** as the verification method. Google gives you a line like
   `<meta name="google-site-verification" content="...">`. In GitHub, open
   `index.html`, click the pencil icon, paste that line right below the
   `<title>` line near the top, and commit.
4. Back in Search Console, click **Verify**, then use **URL inspection** on
   your address and click **Request indexing**.

Your site usually shows up when you search your name within a few days to a few
weeks. Showing up for topics such as "crack spread" takes longer. Real
research papers with full text, and links from LinkedIn or a university
profile, help the most.

## Edit the site

The easiest way to change anything (wording, a new paper, a new experience) is
to ask Claude and upload the new `index.html` it gives you: on GitHub, open the
repository, click **Add file → Upload files**, drop in the file and click
**Commit changes**. The site republishes within a couple of minutes.

For a small text fix you can also edit it on GitHub directly: open `index.html`,
click the pencil icon, use Ctrl/⌘ + F to find the sentence, change it and
commit.

## Where the data comes from

| Source | What | How often it changes |
|---|---|---|
| U.S. EIA daily prices page | Previous business day's crude, fuel, propane, gas and power prices | Every weekday |
| U.S. EIA spot price history | Official daily prices back to 2015 | Published once a week, about a week behind |
| U.S. EIA weekly reports | Gas storage, crude stocks at Cushing | Weekly |
| World Bank Pink Sheet | Monthly gas, fertilizer, grain, oilseed and vegetable oil prices | Early each month |
| USDA Economic Research Service | Monthly ethanol and farm corn prices | Monthly |

All of these are free. The EIA price history and weekly reports come from EIA's
API, which needs a free key saved as a repository secret named `EIA_API_KEY`. Values from EIA's daily
page are shown as preliminary until EIA's official history catches up. If a
source is down, the site keeps the last good data and says so under
**Spreads & Margins**.

Exchange futures prices (NYMEX, ICE) aren't free to republish, so the trackers
use spot and monthly prices. The contango/backwardation tracker reads the WTI
curve from Cushing stocks instead, using EIA's futures history up to April 2024.

## Preview it on your own computer

The trackers load `data/market.json`, which browsers block when you open
`index.html` straight from a folder. To preview locally, open a terminal in
this folder and run:

```
python3 -m http.server
```

Then visit http://localhost:8000.

To refresh the data yourself:

```
pip install -r scripts/requirements.txt
python3 scripts/update_data.py
```

## Prefer Netlify?

In Netlify choose **Add new site → Import an existing project**, connect your
GitHub repository, leave the build command empty and set the publish directory
to `.`. Netlify republishes whenever the workflow saves new data. Then, in
GitHub, go to **Settings → Secrets and variables → Actions → Variables**, add a
variable named `PUBLISH_WITH_NETLIFY` with the value `true` so GitHub stops
publishing its own copy, and leave GitHub Pages turned off.

## Good to know

- GitHub pauses scheduled workflows in a repository that has had no activity
  for 60 days. The daily data commits count as activity, so this shouldn't
  happen, but if updates stop, open the **Actions** tab and re-enable the
  workflow.
- The trackers are for information and research, not investment advice.
