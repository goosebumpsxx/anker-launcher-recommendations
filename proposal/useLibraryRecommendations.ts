import { useEffect, useMemo, useState } from "react";
import { invoke } from "@tauri-apps/api/core";

export interface CatalogGame {
  id: number;
  slug: string;
  title: string;
  steam_app_id?: string | null;
  poster?: string | null;
  cover?: string | null;
  size_gb?: number | null;
  genres?: string[];
  is_working?: boolean;
  nsfw?: boolean;
  available?: boolean;
  downloads?: number;
  hw?: {
    min_gpu?: number | null;
    min_cpu?: number | null;
    min_ram_gb?: number | null;
  } | null;
}

export interface LibraryRow {
  game_id: number;
  slug?: string | null;
  title: string;
  playtime_minutes?: number;
  custom?: unknown;
}

export interface MachineScores {
  gpu: number | null;
  cpu: number | null;
  ram_gb: number | null;
}

export interface RecommendationItem {
  game: CatalogGame;
  score: number;
  matchPct: number;
  reason: string;
  seed: string | null;
  franchiseKey: string;
  runsOk: boolean;
}

interface CachedDetail {
  series?: Array<{
    title: string;
    games: Array<{ id: number; slug: string; title: string }>;
  }>;
  similar?: Array<{ id: number; slug: string; title: string }>;
}

const BROAD_GENRES = new Set(["Singleplayer", "Action", "3D", "Controller"]);

let catalogCache: {
  revision: number;
  games: CatalogGame[] | null;
  promise: Promise<CatalogGame[]> | null;
} = { revision: -1, games: null, promise: null };

async function fetchFullCatalog(revision: number): Promise<CatalogGame[]> {
  if (catalogCache.games && catalogCache.revision === revision) {
    return catalogCache.games;
  }
  if (catalogCache.promise && catalogCache.revision === revision) {
    return catalogCache.promise;
  }
  catalogCache.revision = revision;
  catalogCache.promise = (async () => {
    const all: CatalogGame[] = [];
    const seen = new Set<number>();
    let offset = 0;

    while (offset < 10_000) {
      const page = await invoke<{ games: CatalogGame[]; total: number }>(
        "catalog_browse",
        {
          search: "",
          genre: null,
          sort: "popular",
          includeNsfw: true,
          offset,
          limit: 200,
          filters: null,
          facets: false,
          machine: null,
          exclude: null,
        }
      );
      for (const g of page.games) {
        if (!seen.has(g.id)) {
          seen.add(g.id);
          all.push(g);
        }
      }
      if (page.games.length < 200 || all.length >= page.total) break;
      offset += page.games.length;
    }
    catalogCache.games = all;
    return all;
  })();
  return catalogCache.promise;
}

export function getFranchiseKey(title: string | undefined | null): string {
  const words = (title ?? "")
    .toLowerCase()
    .replace(/[^a-z0-9 ]/g, " ")
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (words.length >= 3 && words[0] === "the") return words.slice(0, 3).join(" ");
  if (words.length >= 2) return words.slice(0, 2).join(" ");
  return words[0] ?? "";
}

export interface UseRecommendationsOptions {
  libraryRows: LibraryRow[] | null | undefined;
  revision?: number;
  limit?: number;
  maxPerFranchise?: number;
  maxPerSeed?: number;
  favorites?: number[];
  hiddenIds?: number[];
  machine?: MachineScores | null;
  isAdultFiltered?: (game: CatalogGame) => boolean;
}

export function useLibraryRecommendations({
  libraryRows,
  revision = 0,
  limit = 18,
  maxPerFranchise = 2,
  maxPerSeed = 3,
  favorites = [],
  hiddenIds = [],
  machine = null,
  isAdultFiltered = () => false,
}: UseRecommendationsOptions) {
  const [state, setState] = useState<{
    items: RecommendationItem[];
    topGenres: string[];
    seeds: string[];
    seedCount: number;
    loading: boolean;
  }>({
    items: [],
    topGenres: [],
    seeds: [],
    seedCount: 0,
    loading: true,
  });

  const [refreshTick, setRefreshTick] = useState(0);

  const libSignature = useMemo(
    () =>
      (libraryRows ?? [])
        .map((r) => `${r.game_id}:${r.playtime_minutes ?? 0}:${r.title ?? ""}`)
        .join("|"),
    [libraryRows]
  );

  useEffect(() => {
    if (!libraryRows || libraryRows.length === 0) {
      setState({ items: [], topGenres: [], seeds: [], seedCount: 0, loading: false });
      return;
    }

    let alive = true;
    const favSet = new Set(favorites);
    const hiddenSet = new Set(hiddenIds);

    (async () => {
      try {
        const allGames = await fetchFullCatalog(revision);
        if (!alive || allGames.length === 0) return;

        const catById = new Map(allGames.map((g) => [g.id, g]));
        const ownedIds = new Set<number>();
        const ownedCatalog: Array<{ game: CatalogGame; row: LibraryRow }> = [];
        const franchises = new Map<string, string>();

        for (const row of libraryRows) {
          if (row.game_id != null) ownedIds.add(row.game_id);
          const cg = catById.get(row.game_id);
          if (cg) ownedCatalog.push({ game: cg, row });

          const fk = getFranchiseKey(cg?.title ?? row.title);
          if (fk.length >= 5 && !franchises.has(fk)) {
            franchises.set(fk, cg?.title ?? row.title);
          }
        }

        // 1. Compute genre IDF across entire catalogue
        const totalDocs = allGames.length || 1;
        const docFreq = new Map<string, number>();
        for (const g of allGames) {
          for (const genre of g.genres ?? []) {
            docFreq.set(genre, (docFreq.get(genre) ?? 0) + 1);
          }
        }
        const idf = new Map<string, number>();
        for (const [genre, count] of docFreq) {
          idf.set(genre, Math.log(totalDocs / (1 + count)));
        }

        // 2. Build player genre taste profile weighted by playtime & favorites
        const genreWeights = new Map<string, number>();
        for (const { game, row } of ownedCatalog) {
          const playtimeWeight = 1 + Math.log1p((row.playtime_minutes ?? 0) / 30);
          const favWeight = favSet.has(game.id) ? 1.35 : 1.0;
          const mult = playtimeWeight * favWeight;

          for (const genre of game.genres ?? []) {
            genreWeights.set(
              genre,
              (genreWeights.get(genre) ?? 0) + mult * (idf.get(genre) ?? 1)
            );
          }
        }

        // 3. Enrich with cached series & similar links (non-blocking local disk lookup)
        const directBoost = new Map<number, number>();
        const reasonMap = new Map<number, string>();
        const seedMap = new Map<number, string>();

        await Promise.all(
          ownedCatalog.slice(0, 25).map(async ({ game }) => {
            try {
              const detail = await invoke<CachedDetail | null>("catalog_game_cached", {
                slug: game.slug,
              });
              if (!detail) return;

              for (const ser of detail.series ?? []) {
                if ((ser.games?.length ?? 0) > 12 || /collection/i.test(ser.title ?? "")) {
                  continue;
                }
                for (const sg of ser.games ?? []) {
                  if (!ownedIds.has(sg.id) && (directBoost.get(sg.id) ?? 0) < 9.5) {
                    directBoost.set(sg.id, 9.5);
                    reasonMap.set(sg.id, `From ${ser.title}`);
                    seedMap.set(sg.id, game.title);
                  }
                }
              }

              for (const sm of detail.similar ?? []) {
                if (!ownedIds.has(sm.id) && (directBoost.get(sm.id) ?? 0) < 6.5) {
                  directBoost.set(sm.id, 6.5);
                  if (!reasonMap.has(sm.id)) {
                    reasonMap.set(sm.id, `Similar to ${game.title}`);
                    seedMap.set(sm.id, game.title);
                  }
                }
              }
            } catch {
              // Ignore missing cache files
            }
          })
        );

        if (!alive) return;

        const jitter = refreshTick > 0 ? () => Math.random() * 2.6 : () => 0;
        const scored: Omit<RecommendationItem, "matchPct">[] = [];

        // 4. Score candidate catalogue games
        for (const g of allGames) {
          if (
            ownedIds.has(g.id) ||
            hiddenSet.has(g.id) ||
            g.is_working === false ||
            g.available === false ||
            isAdultFiltered(g)
          ) {
            continue;
          }

          const genres = g.genres ?? [];
          if (genres.length === 0) continue;

          let normSq = 0;
          let affSum = 0;
          for (const genre of genres) {
            const w = idf.get(genre) ?? 1;
            normSq += w * w;
            affSum += (genreWeights.get(genre) ?? 0) * w;
          }
          const affinity = affSum / (Math.sqrt(normSq) + 1.5);

          let bestSeed: string | null = null;
          let bestSeedScore = 0;
          for (const { game: og } of ownedCatalog) {
            let sharedScore = 0;
            for (const genre of genres) {
              if (og.genres?.includes(genre)) {
                sharedScore += idf.get(genre) ?? 1;
              }
            }
            if (sharedScore > bestSeedScore) {
              bestSeedScore = sharedScore;
              bestSeed = og.title;
            }
          }

          let boost = directBoost.get(g.id) ?? 0;
          let reason = reasonMap.get(g.id) ?? null;
          let seed = seedMap.get(g.id) ?? bestSeed;

          const franchiseKey = getFranchiseKey(g.title);
          if (franchiseKey && franchises.has(franchiseKey)) {
            const ownedTitle = franchises.get(franchiseKey)!;
            if (boost < 8.8) boost = 8.8;
            seed = ownedTitle;
            if (!reason) reason = `Because you have ${ownedTitle}`;
          }

          const popularity = Math.log10(Math.max(10, g.downloads ?? 0)) * 2.1;

          let runsOk = true;
          if (machine && g.hw) {
            if (machine.gpu != null && g.hw.min_gpu != null && g.hw.min_gpu > machine.gpu + 5) {
              runsOk = false;
            }
            if (machine.ram_gb != null && g.hw.min_ram_gb != null && g.hw.min_ram_gb > machine.ram_gb) {
              runsOk = false;
            }
          }

          const total = (affinity + boost + popularity + jitter()) * (runsOk ? 1.0 : 0.65);
          if (total <= 3.5) continue;

          if (!reason) {
            reason = bestSeed
              ? `Because you play ${bestSeed}`
              : `Matches ${genres.slice(0, 2).join(" & ")}`;
          }

          scored.push({
            game: g,
            score: total,
            reason,
            seed,
            franchiseKey,
            runsOk,
          });
        }

        scored.sort((a, b) => b.score - a.score);

        // 5. Diversified top-K selection
        const maxScore = scored[0]?.score || 1;
        const picked: RecommendationItem[] = [];
        const franchiseCounts = new Map<string, number>();
        const seedCounts = new Map<string, number>();
        const seedsFound = new Set<string>();

        for (const item of scored) {
          if (item.franchiseKey && (franchiseCounts.get(item.franchiseKey) ?? 0) >= maxPerFranchise) {
            continue;
          }
          if (item.seed && (seedCounts.get(item.seed) ?? 0) >= maxPerSeed) {
            continue;
          }
          if (item.franchiseKey) {
            franchiseCounts.set(item.franchiseKey, (franchiseCounts.get(item.franchiseKey) ?? 0) + 1);
          }
          if (item.seed) {
            seedCounts.set(item.seed, (seedCounts.get(item.seed) ?? 0) + 1);
            seedsFound.add(item.seed);
          }
          const matchPct = Math.min(99, Math.max(72, Math.round(72 + 27 * (item.score / maxScore))));
          picked.push({ ...item, matchPct });
          if (picked.length >= limit) break;
        }

        const topGenres = [...genreWeights.entries()]
          .filter(([g]) => !BROAD_GENRES.has(g))
          .sort((a, b) => b[1] - a[1])
          .slice(0, 6)
          .map(([g]) => g);

        setState({
          items: picked,
          topGenres,
          seeds: [...seedsFound],
          seedCount: libraryRows.length,
          loading: false,
        });
      } catch {
        if (alive) setState((prev) => ({ ...prev, loading: false }));
      }
    })();

    return () => {
      alive = false;
    };
  }, [
    libSignature,
    revision,
    limit,
    maxPerFranchise,
    maxPerSeed,
    favorites.join(","),
    hiddenIds.join(","),
    JSON.stringify(machine),
    refreshTick,
  ]);

  return {
    ...state,
    shuffle: () => setRefreshTick((n) => n + 1),
  };
}
