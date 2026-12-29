# Anker Launcher — Library Game Recommendations

Adds a **100% local, zero-telemetry "Recommended for you" engine** to **Anker Launcher**, plus a clean TypeScript/React reference implementation for the official AnkerGames developers.

---

## Features

- **Store Home & Library Home Shelves:** Adds a horizontal **Recommended for you** shelf with **`% match` badges** and explainable reasons (*"Similar to Elden Ring"*, *"From Horizon Series"*, *"Because you have The Elder Scrolls III: Morrowind"*).
- **Dedicated "Recommended for you" Page (See all):**
  - Displays up to **72 diversified recommendations** exclusively matched to your Library.
  - **"Because of…" Seed Dropdown:** Filter picks by a specific installed game in your Library.
  - **Top Taste Genre Chips & "Runs on this PC" Filter:** Cross-checks games against your detected GPU score and RAM.
  - **Shuffle Picks:** Surfaces fresh high-affinity titles below the top tier.
- **Custom Game Support:** Even non-catalogue custom `.exe` games added to your Library contribute franchise matches!
- **Resilient Across Launcher Updates:** Dynamically resolves Vite-minified symbols via structural AST/regex matching and re-packs the embedded Tauri Brotli asset in-place with an automatic `.bak` backup.

---

## 1. Community Patcher Usage

### Requirements
- Windows (64-bit Anker Launcher installation)
- Python 3.10+ and `brotli`:
  ```powershell
  pip install -r requirements.txt
  ```

### Patch Anker Launcher
*(Re-run anytime after Anker Launcher auto-updates)*
```powershell
python patch_anker.py
```

### Other Commands
```powershell
# Check if your installation is currently patched
python patch_anker.py --status

# Test symbol resolution & Brotli size without modifying any files
python patch_anker.py --dry-run

# Restore the original unmodified binary from anker-launcher.exe.bak
python patch_anker.py --restore
```

---

## 2. Official Developer Feature Proposal (`proposal/`)

Because Anker Launcher does not have a public GitHub source repository, [`proposal/`](./proposal/) contains a drop-in upstream specification and clean TypeScript/React components ready to share with the AnkerGames team (via their Discord or `ankergames.net/contact`):

- [`proposal/FEATURE_PROPOSAL.md`](./proposal/FEATURE_PROPOSAL.md) — UX spec, IDF scoring math, diversity rules, and zero-backend architecture.
- [`proposal/useLibraryRecommendations.ts`](./proposal/useLibraryRecommendations.ts) — Clean React hook using Anker's existing Tauri IPC (`catalog_browse`, `catalog_game_cached`, `hardware_profile`).
- [`proposal/RecommendedViews.tsx`](./proposal/RecommendedViews.tsx) — Clean `<RecommendedShelf />` and `<RecommendedPage />` components built on Anker's native UI primitives.

---

## License
[MIT](./LICENSE)
