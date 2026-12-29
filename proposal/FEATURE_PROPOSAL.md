# Feature Proposal: Library-Based Game Recommendations ("Recommended for you")

## Summary
Add a **100% client-side, zero-backend-cost** recommendation engine to **Anker Launcher** that suggests games from the synced local catalogue based on what the player already has in their Library (both AnkerGames catalogue installs and custom non-catalogue games), playtime, favorites, and hardware profile.

- **Zero API / server load:** Runs entirely locally in React using existing Tauri commands (`catalog_browse`, `catalog_game_cached`, `library_list`, `hardware_profile`, and `preferences_get`).
- **Zero new dependencies or CSS:** Reuses Anker's existing design system (`Shelf`, `Capsule`, `Tag`, `IntentChip`, `Select`, `.ak-store-shelf`, `.ak-browse`, `.ak-browse-grid`).
- **Instant (<25 ms scoring across ~2,400 catalogue entries)** and automatically respects **Hide adult games**, **Hidden library games**, and **Unavailable/Coming soon** states.

---

## UX & Surface Area

1. **Store Home Shelf (`<RecommendedShelf />`)**
   - Placed at the top of Store Home shelves (above *Updated this week*) whenever the user has ≥1 game in their Library.
   - Subtitle summarizes seed count and top 3 taste genres (e.g., `Based on 14 games in your Library · Top taste: RPG, Souls-like, Open World`).
   - Each `Capsule` card shows:
     - **Match badge** (`Tag` tone `"ok"`): e.g. `96% match`
     - **Explainable reason** (`meta` slot): e.g. `Similar to Elden Ring`, `From Horizon Series`, `Because you have The Elder Scrolls III: Morrowind`, or `Because you play Cyberpunk 2077`.
   - Clicking **See all** pushes `{ name: "store", view: "recommended" }` onto the navigation stack.

2. **Library Home Shelf (`<RecommendedShelf />`)**
   - Rendered below **Collections** on Library Home (hidden when inside a specific collection or when search/filters are active).
   - Clicking **See all** navigates directly to the dedicated `Recommended for you` view.

3. **Dedicated Full-Grid View (`<RecommendedPage />`)**
   - Opened exclusively from the **Recommended for you → See all** action (other shelves keep their existing Browse filter behavior).
   - Displays up to **72 diversified recommendations** in `.ak-browse-grid`.
   - **Interactive controls:**
     - **"Because of…" Seed Filter (`Select`):** Filter picks down to a single Library game (e.g. *Because of Phantom Blade Zero*).
     - **Top Taste Genre Chips (`IntentChip`):** One-click toggle across the player's top 6 weighted genres.
     - **Runs on this PC (`IntentChip`):** Filters out titles exceeding the machine's detected GPU score / RAM.
     - **Shuffle picks (`Button`):** Applies controlled score jitter to surface fresh discoveries below the top tier.
   - **History integration:** Updating the Store route key helper (`route.name === "store" && !route.view ? "store" : null`) gives `view: "recommended"` its own history stack entry so both the header **Back** button and top-bar Back/Forward arrows work natively.

---

## Ranking Algorithm Overview

For each candidate game $g$ in the local catalogue (excluding owned IDs, hidden IDs, broken builds, coming-soon entries, and adult titles when adult filtering is active):

1. **IDF-Weighted Genre Affinity:**
   - Compute inverse document frequency across all $N$ catalogue games for every genre tag $t$:
     $$\text{IDF}(t) = \ln\left(\frac{N}{1 + \text{df}(t)}\right)$$
     *(Automatically downweights ubiquitous tags like `Singleplayer` or `Action` and elevates specific tags like `Souls-like`, `Cyberpunk`, `Immersive Sim`, `Tactical`, or `Wargame`.)*
   - Build the user's taste vector $W(t)$ across owned catalogue games $o \in \mathcal{O}$, weighted by playtime and favorite status:
     $$W(t) = \sum_{o \in \mathcal{O},\, t \in \text{genres}(o)} \left(1 + \ln\left(1 + \frac{\text{playtime\_min}(o)}{30}\right)\right) \cdot \left(1.35 \text{ if fav}(o) \text{ else } 1.0\right) \cdot \text{IDF}(t)$$
   - Normalized candidate affinity:
     $$\text{Affinity}(g) = \frac{\sum_{t \in \text{genres}(g)} W(t)\cdot \text{IDF}(t)}{\sqrt{\sum_{t \in \text{genres}(g)} \text{IDF}(t)^2} + 1.5}$$

2. **Series, Similar & Custom-Game Franchise Signals:**
   - Reads locally cached `catalog_game_cached` snapshots for owned games:
     - Same **Series** (excluding >12-item generic anthology collections): `+9.5` boost (`"From <Series>"`)
     - Curated **Similar** list: `+6.5` boost (`"Similar to <Title>"`)
   - **Normalized Franchise Prefix Key** across *both* catalogue and custom non-catalogue games (e.g., an added `The Elder Scrolls III: Morrowind` exe matches `the elder scrolls` → `+8.8` boost on *Skyrim* and *Oblivion* with `"Because you have The Elder Scrolls III: Morrowind"`).

3. **Popularity Prior & Hardware Penalty:**
   - Mild log-popularity quality prior: $+2.1 \cdot \log_{10}(\max(10, \text{downloads}))$.
   - Hardware check against `hardware_profile` (`min_gpu` vs resolved GPU score `+5` tolerance, and `min_ram_gb` vs system RAM): applies a `0.65x` multiplier when above spec rather than hard-hiding (unless the user toggles *Runs on this PC*).

4. **Franchise & Seed Diversity Cap:**
   - Greedy selection caps results at **max 2 per franchise** and **max 3 per seed game** on the horizontal shelf (4 / 8 on the full 72-game page) so a single 7-game franchise never monopolizes the strip.

---

## Reference Implementation Files
- [`useLibraryRecommendations.ts`](./useLibraryRecommendations.ts) — Drop-in React hook with memoized catalogue caching, IDF scoring, `catalog_game_cached` enrichment, and diversity pass.
- [`RecommendedViews.tsx`](./RecommendedViews.tsx) — Drop-in `<RecommendedShelf />`, `<RecommendedPage />`, and 3-line router integration diff.
