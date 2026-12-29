import React, { useMemo, useState } from "react";
import {
  LibraryRow,
  MachineScores,
  RecommendationItem,
  useLibraryRecommendations,
  CatalogGame,
} from "./useLibraryRecommendations";

// Replace these placeholder imports with Anker's internal UI primitives:
// import { Shelf, Capsule, Tag, Button, Select, IntentChip, EmptyState } from "@/ui";
// import { ArrowLeft, RefreshCw, Wand } from "lucide-react";
declare const Shelf: React.FC<any>;
declare const Capsule: React.FC<any>;
declare const Tag: React.FC<any>;
declare const Button: React.FC<any>;
declare const Select: React.FC<any>;
declare const IntentChip: React.FC<any>;
declare const EmptyState: React.FC<any>;
declare function resolveCapsuleImages(game: CatalogGame): string[];

interface RecommendedTileProps {
  item: RecommendationItem;
  focusKey: string;
  cellClassName?: string;
  onOpenGame: (slug: string) => void;
}

export function RecommendedTile({
  item,
  focusKey,
  cellClassName = "ak-store-cell",
  onOpenGame,
}: RecommendedTileProps) {
  return (
    <li className={cellClassName}>
      <Capsule
        className="ak-store-tile"
        title={item.game.title}
        image={resolveCapsuleImages(item.game)}
        adult={item.game.nsfw}
        data-focus-key={focusKey}
        data-game={item.game.id}
        badge={
          <Tag tone="ok" dot={false}>
            {item.matchPct}% match
          </Tag>
        }
        meta={
          <span
            style={{
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
              maxWidth: 160,
              display: "inline-block",
            }}
            title={item.reason}
          >
            {item.reason}
          </span>
        }
        onClick={() => onOpenGame(item.game.slug)}
      />
    </li>
  );
}

export interface RecommendedShelfProps {
  libraryRows: LibraryRow[] | null | undefined;
  revision?: number;
  contextId?: "home" | "lib";
  favorites?: number[];
  hiddenIds?: number[];
  machine?: MachineScores | null;
  isAdultFiltered?: (game: CatalogGame) => boolean;
  onOpenGame: (slug: string) => void;
  onSeeAll?: () => void;
}

export function RecommendedShelf({
  libraryRows,
  revision = 0,
  contextId = "home",
  favorites,
  hiddenIds,
  machine,
  isAdultFiltered,
  onOpenGame,
  onSeeAll,
}: RecommendedShelfProps) {
  const rec = useLibraryRecommendations({
    libraryRows,
    revision,
    limit: 18,
    maxPerFranchise: 2,
    maxPerSeed: 3,
    favorites,
    hiddenIds,
    machine,
    isAdultFiltered,
  });

  if (rec.items.length === 0) return null;

  const aside =
    rec.topGenres.length > 0
      ? `Based on ${rec.seedCount} games in your Library · Top taste: ${rec.topGenres
          .slice(0, 3)
          .join(", ")}`
      : `Based on ${rec.seedCount} games in your Library`;

  return (
    <div className="ak-rec-wrap">
      <Shelf
        id={`recommended-${contextId}`}
        title="Recommended for you"
        aside={aside}
        onSeeAll={onSeeAll}
      >
        {rec.items.map((item) => (
          <RecommendedTile
            key={`rec-${item.game.id}`}
            item={item}
            focusKey={`${contextId}-rec-${item.game.id}`}
            onOpenGame={onOpenGame}
          />
        ))}
      </Shelf>
    </div>
  );
}

export interface RecommendedPageProps {
  libraryRows: LibraryRow[] | null | undefined;
  revision?: number;
  favorites?: number[];
  hiddenIds?: number[];
  machine?: MachineScores | null;
  isAdultFiltered?: (game: CatalogGame) => boolean;
  onOpenGame: (slug: string) => void;
  onBack: () => void;
}

export function RecommendedPage({
  libraryRows,
  revision = 0,
  favorites,
  hiddenIds,
  machine,
  isAdultFiltered,
  onOpenGame,
  onBack,
}: RecommendedPageProps) {
  const rec = useLibraryRecommendations({
    libraryRows,
    revision,
    limit: 72,
    maxPerFranchise: 4,
    maxPerSeed: 8,
    favorites,
    hiddenIds,
    machine,
    isAdultFiltered,
  });

  const [genreFilter, setGenreFilter] = useState<string | null>(null);
  const [seedFilter, setSeedFilter] = useState<string>("all");
  const [pcOnly, setPcOnly] = useState<boolean>(false);

  const filtered = useMemo(
    () =>
      rec.items.filter((item) => {
        if (pcOnly && !item.runsOk) return false;
        if (genreFilter && !(item.game.genres ?? []).includes(genreFilter)) return false;
        if (seedFilter !== "all" && item.seed !== seedFilter) return false;
        return true;
      }),
    [rec.items, genreFilter, seedFilter, pcOnly]
  );

  const seedOptions = useMemo(
    () => [
      { value: "all", label: "All Library games" },
      ...rec.seeds.map((s) => ({ value: s, label: `Because of ${s}` })),
    ],
    [rec.seeds]
  );

  return (
    <div className="ak-browse">
      <header className="ak-browse-head">
        <div className="ak-browse-title-row">
          <Button size="sm" variant="quiet" onClick={onBack}>
            Back
          </Button>
          <h1 className="ak-h-page ak-browse-title">Recommended for you</h1>
          <p className="ak-browse-count" aria-live="polite">
            {filtered.length} recommended games · Based on {rec.seedCount} games in your Library
          </p>
        </div>

        <div className="ak-browse-tools">
          {rec.seeds.length > 1 && (
            <Select
              size="tool"
              label="Filter by Library game"
              hideLabel
              className="ak-browse-sort"
              value={seedFilter}
              options={seedOptions}
              onValueChange={setSeedFilter}
            />
          )}
          <IntentChip pressed={pcOnly} onClick={() => setPcOnly((v) => !v)}>
            Runs on this PC
          </IntentChip>
          <Button size="sm" className="ak-browse-tool" onClick={rec.shuffle}>
            Shuffle picks
          </Button>
        </div>
      </header>

      {rec.topGenres.length > 0 && (
        <div
          className="ak-store-intents"
          style={{ marginTop: 14, marginBottom: 18 }}
          role="toolbar"
          aria-label="Filter recommended genres"
        >
          <IntentChip pressed={genreFilter === null} onClick={() => setGenreFilter(null)}>
            All top tastes
          </IntentChip>
          {rec.topGenres.map((genre) => (
            <IntentChip
              key={genre}
              pressed={genreFilter === genre}
              onClick={() => setGenreFilter((cur) => (cur === genre ? null : genre))}
            >
              {genre}
            </IntentChip>
          ))}
        </div>
      )}

      {filtered.length > 0 ? (
        <ul className="ak-browse-grid" style={{ marginTop: 16 }}>
          {filtered.map((item) => (
            <RecommendedTile
              key={`recp-${item.game.id}`}
              item={item}
              cellClassName="ak-browse-cell"
              focusKey={`recpage-${item.game.id}`}
              onOpenGame={onOpenGame}
            />
          ))}
        </ul>
      ) : (
        <EmptyState
          headingLevel={2}
          title={
            rec.loading
              ? "Finding recommendations…"
              : "No recommendations match those filters"
          }
          actions={
            genreFilter || seedFilter !== "all" || pcOnly ? (
              <Button
                onClick={() => {
                  setGenreFilter(null);
                  setSeedFilter("all");
                  setPcOnly(false);
                }}
              >
                Reset filters
              </Button>
            ) : null
          }
        />
      )}
    </div>
  );
}
