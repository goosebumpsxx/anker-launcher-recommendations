#!/usr/bin/env python3
"""
patch_anker.py — Community Recommendation Engine Patcher for Anker Launcher.

Automatically locates Anker Launcher's embedded Tauri frontend bundle inside
`anker-launcher.exe`, resolves minified symbols structurally via regex (making it
resilient across Vite rebuilds), injects the "Recommended for you" shelf + full
72-game recommendation page, and re-packs the Brotli asset in-place with an
automatic `.bak` backup.

Usage:
  python patch_anker.py              # Patch installed Anker Launcher
  python patch_anker.py --status     # Check if already patched
  python patch_anker.py --dry-run    # Test symbol resolution & compression without writing
  python patch_anker.py --restore    # Restore original binary from .bak
  python patch_anker.py --exe PATH   # Specify custom path to anker-launcher.exe
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

try:
    import brotli
except ImportError:
    print("Error: 'brotli' Python package is required. Install it with:\n  pip install brotli", file=sys.stderr)
    sys.exit(1)


PATCH_MARKER = "AnkerRecPage"


def default_exe_path() -> Path:
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            Path(local_app_data) / "AnkerLauncher" / "current" / "anker-launcher.exe",
            Path(local_app_data) / "AnkerLauncher" / "anker-launcher.exe",
        ]
        for c in candidates:
            if c.exists() and c.stat().st_size > 5_000_000:
                return c
        return candidates[0]
    else:
        # Linux / AppImage fallback locations
        home = Path.home()
        for c in [
            home / ".local" / "bin" / "anker-launcher",
            Path("/usr/bin/anker-launcher"),
        ]:
            if c.exists():
                return c
        return home / ".local" / "bin" / "anker-launcher"


def stop_running_launcher() -> bool:
    """Stop running anker-launcher process on Windows before writing the executable."""
    if sys.platform != "win32":
        return False
    res = subprocess.run(
        ["taskkill", "/F", "/IM", "anker-launcher.exe"],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0


def parse_pe_sections(data: bytes | bytearray):
    if data[:2] != b"MZ":
        raise ValueError("Target binary is not a Windows PE executable (MZ header missing).")
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        raise ValueError("Invalid PE signature.")
    num_sections = struct.unpack_from("<H", data, e_lfanew + 6)[0]
    opt_hdr_size = struct.unpack_from("<H", data, e_lfanew + 20)[0]
    magic = struct.unpack_from("<H", data, e_lfanew + 24)[0]
    if magic != 0x20B:
        raise ValueError("Expected 64-bit PE32+ executable.")
    image_base = struct.unpack_from("<Q", data, e_lfanew + 24 + 24)[0]
    sections = []
    sec_off = e_lfanew + 24 + opt_hdr_size
    for i in range(num_sections):
        name, vsize, rva, raw_size, raw_ptr = struct.unpack_from("<8sIIII", data, sec_off + i * 40)
        sections.append((name.rstrip(b"\0").decode(errors="ignore"), rva, vsize, raw_ptr, raw_size))
    return image_base, sections


def offset_to_rva(off: int, sections) -> int | None:
    for _, rva, _, raw_ptr, raw_size in sections:
        if raw_ptr <= off < raw_ptr + raw_size:
            return rva + (off - raw_ptr)
    return None


def va_to_offset(va: int, image_base: int, sections) -> int | None:
    rva_t = va - image_base
    for _, rva, _, raw_ptr, raw_size in sections:
        if rva <= rva_t < rva + raw_size:
            return raw_ptr + (rva_t - rva)
    return None


def locate_app_js_asset(data: bytes | bytearray) -> tuple[int, str, int, int]:
    """
    Dynamically scan the Tauri embedded asset table in `.rdata` to find `/assets/App-*.js`.
    Returns: (table_entry_offset, asset_path, data_file_offset, max_slot_bytes)
    """
    image_base, sections = parse_pe_sections(data)

    for m in re.finditer(rb"/assets/App-[A-Za-z0-9_-]+\.js", data):
        str_off = m.start()
        str_len = m.end() - m.start()
        rva = offset_to_rva(str_off, sections)
        if rva is None:
            continue
        target_va = image_base + rva
        entry_prefix = struct.pack("<QQ", target_va, str_len)
        pos = data.find(entry_prefix)
        while pos != -1:
            data_va, data_len = struct.unpack_from("<QQ", data, pos + 16)
            data_off = va_to_offset(data_va, image_base, sections)
            if data_off is not None and 50_000 <= data_len <= 10_000_000:
                asset_path = bytes(data[str_off : str_off + str_len]).decode("ascii")
                return pos, asset_path, data_off, data_len
            pos = data.find(entry_prefix, pos + 1)

    raise RuntimeError("Could not locate embedded Tauri '/assets/App-*.js' asset entry in binary.")


def must_match(pattern: str, text: str, desc: str) -> re.Match:
    m = re.search(pattern, text)
    if not m:
        raise RuntimeError(f"Symbol resolution failed for [{desc}]. Launcher bundle structure may have changed.")
    return m


def resolve_symbols_and_patch(orig_js: str) -> str:
    """
    Dynamically resolve minified identifiers from App-*.js and inject:
    1) useAnkerRecs() + AnkerRecTile + AnkerRecShelf + AnkerRecPage
    2) Store Home shelf + `onRecommended` navigation
    3) Store Wrapper (`view === "recommended"`) + route history key fix
    4) Library Home shelf + `onRecommended` navigation
    """
    if PATCH_MARKER in orig_js:
        raise RuntimeError("This bundle already contains the Recommendation Engine patch.")

    # 1. Core imports from index-*.js: jsx runtime `e`, React `c`, invoke `G`, components `R` (Button), `kt` (Select), `Ko` (Capsule), `Ns` (IntentChip), `Oe` (Refresh icon), `mi` (Back arrow icon)
    jsx_m = must_match(r"\b([A-Za-z0-9_$]+)\.jsxs\(", orig_js, "JSX runtime (`e`)")
    sym_e = jsx_m.group(1)

    react_m = must_match(r"\b([A-Za-z0-9_$]+)\.useSyncExternalStore\(", orig_js, "React namespace (`c`)")
    sym_c = react_m.group(1)

    inv_m = must_match(r'([A-Za-z0-9_$]+)\("catalog_game_cached"', orig_js, "Tauri invoke helper (`G`)")
    sym_G = inv_m.group(1)

    # 2. Internal helpers: catalog_browse (`is`), adult filter (`wa`, `Yt`), machine scores (`kg`), library prefs (`fi`), coming-soon check (`mx`), capsule images (`ai`), Tag (`Ee`), Shelf (`da`), EmptyState (`St`), Wand icon (`Wv`)
    sym_browse = must_match(
        r"function ([A-Za-z0-9_$]+)\([A-Za-z0-9_$]+\)\{return " + re.escape(sym_G) + r'\("catalog_browse"',
        orig_js,
        "catalog_browse wrapper",
    ).group(1)

    adult_m = must_match(
        r"function ([A-Za-z0-9_$]+)\(\)\{return "
        + re.escape(sym_c)
        + r"\.useSyncExternalStore\([A-Za-z0-9_$]+,\(\)=>[A-Za-z0-9_$]+,\(\)=>[A-Za-z0-9_$]+\)\}function ([A-Za-z0-9_$]+)\([A-Za-z0-9_$,]+\)\{if\(!",
        orig_js,
        "adult filter hooks (`wa`, `Yt`)",
    )
    sym_wa, sym_Yt = adult_m.group(1), adult_m.group(2)

    sym_kg = must_match(
        r"function ([A-Za-z0-9_$]+)\(\)\{const\{profile:[A-Za-z0-9_$]+\}=[A-Za-z0-9_$]+\(\)",
        orig_js,
        "machine hardware score hook (`kg`)",
    ).group(1)

    sym_mx = must_match(
        r'const ([A-Za-z0-9_$]+)=[A-Za-z0-9_$]+=>"available"in [A-Za-z0-9_$]+&&[A-Za-z0-9_$]+\.available===!1',
        orig_js,
        "coming soon predicate (`mx`)",
    ).group(1)

    sym_ai = must_match(
        r"const ([A-Za-z0-9_$]+)=([A-Za-z0-9_$]+)=>\[[A-Za-z0-9_$]+\(\2\.steam_app_id\)\?\.portrait,\2\.poster,\2\.cover\]",
        orig_js,
        "capsule image resolver (`ai`)",
    ).group(1)

    tile_m = must_match(
        r'className:"ak-store-cell",children:' + re.escape(sym_e) + r'\.jsx\(([A-Za-z0-9_$]+),\{className:"ak-store-tile ak-store-soon"',
        orig_js,
        "Capsule component (`Ko`)",
    )
    sym_Ko = tile_m.group(1)

    tag_m = must_match(
        r'function ([A-Za-z0-9_$]+)\(\{tone:[A-Za-z0-9_$]+="neutral",dot:',
        orig_js,
        "Tag component (`Ee`)",
    )
    sym_Ee = tag_m.group(1)

    shelf_m = must_match(
        r'function ([A-Za-z0-9_$]+)\(\{id:[A-Za-z0-9_$]+,title:[A-Za-z0-9_$]+,aside:[A-Za-z0-9_$]+,onSeeAll:',
        orig_js,
        "Store Shelf component (`da`)",
    )
    sym_da = shelf_m.group(1)

    # Extract Button (`R`), back arrow (`mi`), forward arrow (`ga`) from Shelf (`da`)
    da_pos = shelf_m.start()
    da_chunk = orig_js[da_pos : da_pos + 1800]
    btn_m = must_match(
        re.escape(sym_e) + r'\.jsx\(([A-Za-z0-9_$]+),\{size:"sm",variant:"quiet",iconEnd:[A-Za-z0-9_$]+,className:"ak-store-see-all"',
        da_chunk,
        "Button component (`R`)",
    )
    sym_R = btn_m.group(1)

    back_icon_m = must_match(
        r'icon:([A-Za-z0-9_$]+),mirror:!0,label:[A-Za-z0-9_$]+\("store\.shelf\.back"',
        da_chunk,
        "Back arrow icon (`mi`)",
    )
    sym_mi = back_icon_m.group(1)

    retry_icon_m = must_match(
        re.escape(sym_e) + r'\.jsx\(' + re.escape(sym_R) + r',\{size:"sm",icon:([A-Za-z0-9_$]+),onClick:[A-Za-z0-9_$]+\.retry',
        orig_js,
        "Refresh icon (`Oe`)",
    )
    sym_Oe = retry_icon_m.group(1)

    chip_m = must_match(
        re.escape(sym_e) + r'\.jsx\(([A-Za-z0-9_$]+),\{pressed:!1,"data-focus-key":"intent-soon"',
        orig_js,
        "IntentChip component (`Ns`)",
    )
    sym_Ns = chip_m.group(1)

    select_m = must_match(
        re.escape(sym_e) + r'\.jsx\(([A-Za-z0-9_$]+),\{size:"tool",label:[A-Za-z0-9_$]+\("store\.browse\.sortLabel"',
        orig_js,
        "Select component (`kt`)",
    )
    sym_kt = select_m.group(1)

    prefs_m = must_match(
        r",[A-Za-z0-9_$]+=([A-Za-z0-9_$]+)\(\),[A-Za-z0-9_$]+=[A-Za-z0-9_$]+\([A-Za-z0-9_$]+,[A-Za-z0-9_$]+\),[A-Za-z0-9_$]+=" + re.escape(sym_kg) + r"\(\)",
        orig_js,
        "library preferences hook (`fi`)",
    )
    sym_fi = prefs_m.group(1)

    empty_m = must_match(
        re.escape(sym_e) + r'\.jsx\(([A-Za-z0-9_$]+),\{icon:[A-Za-z0-9_$]+,headingLevel:2,title:[A-Za-z0-9_$]+\("store\.ca5c3b570564"',
        orig_js,
        "EmptyState component (`St`)",
    )
    sym_St = empty_m.group(1)

    wand_m = re.search(r'const [A-Za-z0-9_$]+=\{name:"wand"[\s\S]{0,600}?const ([A-Za-z0-9_$]+)=[A-Za-z0-9_$]+\([A-Za-z0-9_$]+\);', orig_js)
    sym_Wv = wand_m.group(1) if wand_m else sym_Oe

    # Locate Store Home component (`Pw`)
    pw_m = must_match(
        r"function ([A-Za-z0-9_$]+)\(\{revision:([A-Za-z0-9_$]+),facets:([A-Za-z0-9_$]+),onBrowse:([A-Za-z0-9_$]+),onHeroCovered:([A-Za-z0-9_$]+),notices:([A-Za-z0-9_$]+),emptyState:([A-Za-z0-9_$]+)\}\)\{",
        orig_js,
        "Store Home component (`Pw`)",
    )
    sym_Pw, pw_rev, pw_facets, pw_onBrowse, pw_hero, pw_notices, pw_empty = pw_m.groups()
    pw_chunk = orig_js[pw_m.start() : pw_m.start() + 3500]
    pw_ctx_m = must_match(r"const\{t:[A-Za-z0-9_$]+\}=[A-Za-z0-9_$]+\(\),([A-Za-z0-9_$]+)=[A-Za-z0-9_$]+\(\)", pw_chunk, "Store context variable in Pw")
    pw_ctx_var = pw_ctx_m.group(1)

    # Build injected recommendation engine using dynamically resolved symbols
    rec_code = f"""
let _akCatCache={{rev:-1,games:null,promise:null}};
async function _akFetchCatalog(rev){{
  if(_akCatCache.games&&_akCatCache.rev===rev)return _akCatCache.games;
  if(_akCatCache.promise&&_akCatCache.rev===rev)return _akCatCache.promise;
  _akCatCache.rev=rev;
  _akCatCache.promise=(async()=>{{
    const all=[],seen=new Set;
    let off=0;
    for(;off<10000;){{
      const res=await {sym_browse}({{search:"",sort:"popular",offset:off,limit:200,includeNsfw:!0}});
      for(const g of res.games)if(!seen.has(g.id)){{seen.add(g.id);all.push(g);}}
      if(res.games.length<200||all.length>=res.total)break;
      off+=res.games.length;
    }}
    _akCatCache.games=all;
    return all;
  }})();
  return _akCatCache.promise;
}}
function _akFranchiseKey(title){{
  const w=(title||"").toLowerCase().replace(/[^a-z0-9 ]/g," ").trim().split(/\\s+/).filter(Boolean);
  if(w.length>=3&&w[0]==="the")return w.slice(0,3).join(" ");
  if(w.length>=2)return w.slice(0,2).join(" ");
  return w[0]||"";
}}
function useAnkerRecs(libraryRows,revision=0,limit=18,fkMax=2,seedMax=3){{
  const adult={sym_wa}(),machine={sym_kg}(),prefs={sym_fi}(),favSet={sym_c}.useMemo(()=>new Set(prefs.preferences?.favorites??[]),[prefs.preferences]),hiddenSet={sym_c}.useMemo(()=>new Set(prefs.preferences?.hidden??[]),[prefs.preferences]);
  const[state,setState]={sym_c}.useState({{items:[],topGenres:[],seeds:[],seedCount:0,loading:!0}});
  const libKey={sym_c}.useMemo(()=>(libraryRows??[]).map(r=>`${{r.game_id}}:${{r.playtime_minutes||0}}:${{r.title||""}}`).join("|"),[libraryRows]);
  const[refreshTick,setRefreshTick]={sym_c}.useState(0);
  {sym_c}.useEffect(()=>{{
    if(!libraryRows||libraryRows.length===0){{setState({{items:[],topGenres:[],seeds:[],seedCount:0,loading:!1}});return;}}
    let alive=!0;
    (async()=>{{
      try{{
        const allGames=await _akFetchCatalog(revision);
        if(!alive||!allGames?.length)return;
        const catById=new Map(allGames.map(g=>[g.id,g]));
        const ownedIds=new Set,ownedCatalog=[],franchises=new Map;
        for(const r of libraryRows){{
          if(r.game_id!=null)ownedIds.add(r.game_id);
          const cg=catById.get(r.game_id);
          if(cg)ownedCatalog.push({{game:cg,row:r}});
          const fk=_akFranchiseKey(cg?.title||r.title);
          if(fk.length>=5&&!franchises.has(fk))franchises.set(fk,cg?.title||r.title);
        }}
        const N=allGames.length||1,df=new Map;
        for(const g of allGames)for(const gen of g.genres??[])df.set(gen,(df.get(gen)||0)+1);
        const idf=new Map;
        for(const[gen,cnt]of df)idf.set(gen,Math.log(N/(1+cnt)));
        const genreWeights=new Map;
        for(const{{game:cg,row:r}}of ownedCatalog){{
          const mult=(1+Math.log1p((r.playtime_minutes||0)/30))*(favSet.has(cg.id)?1.35:1);
          for(const gen of cg.genres??[])genreWeights.set(gen,(genreWeights.get(gen)||0)+mult*(idf.get(gen)||1));
        }}
        const directBoost=new Map,reasonMap=new Map,seedMap=new Map;
        await Promise.all(ownedCatalog.slice(0,25).map(async({{game:cg}})=>{{
          try{{
            const det=await {sym_G}("catalog_game_cached",{{slug:cg.slug}});
            if(!det)return;
            for(const ser of det.series??[]){{
              if((ser.games?.length??0)>12||/collection/i.test(ser.title||""))continue;
              for(const sg of ser.games??[])if(!ownedIds.has(sg.id)){{
                if((directBoost.get(sg.id)||0)<9.5){{directBoost.set(sg.id,9.5);reasonMap.set(sg.id,`From ${{ser.title}}`);seedMap.set(sg.id,cg.title);}}
              }}
            }}
            for(const sm of det.similar??[])if(!ownedIds.has(sm.id)){{
              if((directBoost.get(sm.id)||0)<6.5){{directBoost.set(sm.id,6.5);if(!reasonMap.has(sm.id)){{reasonMap.set(sm.id,`Similar to ${{cg.title}}`);seedMap.set(sm.id,cg.title);}}}}
            }}
          }}catch{{}}
        }}));
        if(!alive)return;
        const jitter=refreshTick>0?()=>Math.random()*2.6:()=>0;
        const scored=[];
        for(const g of allGames){{
          if(ownedIds.has(g.id)||hiddenSet.has(g.id)||g.is_working===!1||{sym_Yt}(adult,g)||{sym_mx}(g))continue;
          const gens=g.genres??[];
          if(!gens.length)continue;
          let normSq=0,affSum=0;
          for(const gen of gens){{const w=idf.get(gen)||1;normSq+=w*w;affSum+=(genreWeights.get(gen)||0)*w;}}
          const aff=affSum/(Math.sqrt(normSq)+1.5);
          let bestSeed=null,bestSeedSc=0;
          for(const{{game:og}}of ownedCatalog){{
            let sc=0;
            for(const gen of gens)if(og.genres?.includes(gen))sc+=idf.get(gen)||1;
            if(sc>bestSeedSc){{bestSeedSc=sc;bestSeed=og.title;}}
          }}
          let boost=directBoost.get(g.id)||0,reason=reasonMap.get(g.id)||null,seed=seedMap.get(g.id)||bestSeed;
          const fk=_akFranchiseKey(g.title);
          if(fk&&franchises.has(fk)){{
            const srcTitle=franchises.get(fk);
            if(boost<8.8)boost=8.8;
            seed=srcTitle;
            if(!reason)reason=`Because you have ${{srcTitle}}`;
          }}
          const pop=Math.log10(Math.max(10,g.downloads||0))*2.1;
          let runsOk=!0;
          if(machine&&g.hw){{
            if(machine.gpu!=null&&g.hw.min_gpu!=null&&g.hw.min_gpu>machine.gpu+5)runsOk=!1;
            if(machine.ram_gb!=null&&g.hw.min_ram_gb!=null&&g.hw.min_ram_gb>machine.ram_gb)runsOk=!1;
          }}
          const total=(aff+boost+pop+jitter())*(runsOk?1:.65);
          if(total<=3.5)continue;
          if(!reason)reason=bestSeed?`Because you play ${{bestSeed}}`:`Matches ${{gens.slice(0,2).join(" & ")}}`;
          scored.push({{score:total,game:g,reason,seed,fk,runsOk}});
        }}
        scored.sort((a,b)=>b.score-a.score);
        const maxScore=scored[0]?.score||1,picked=[],fkCnt=new Map,seedCnt=new Map,seedsFound=new Set;
        for(const it of scored){{
          if(it.fk&&(fkCnt.get(it.fk)||0)>=fkMax)continue;
          if(it.seed&&(seedCnt.get(it.seed)||0)>=seedMax)continue;
          if(it.fk)fkCnt.set(it.fk,(fkCnt.get(it.fk)||0)+1);
          if(it.seed){{seedCnt.set(it.seed,(seedCnt.get(it.seed)||0)+1);seedsFound.add(it.seed);}}
          const pct=Math.min(99,Math.max(72,Math.round(72+27*(it.score/maxScore))));
          picked.push({{...it,matchPct:pct}});
          if(picked.length>=limit)break;
        }}
        const topGenres=[...genreWeights.entries()].filter(([g])=>!["Singleplayer","Action","3D","Controller"].includes(g)).sort((a,b)=>b[1]-a[1]).slice(0,6).map(([g])=>g);
        setState({{items:picked,topGenres,seeds:[...seedsFound],seedCount:libraryRows.length,loading:!1}});
      }}catch{{
        if(alive)setState(s=>({{...s,loading:!1}}));
      }}
    }})();
    return()=>{{alive=!1;}};
  }},[libKey,revision,limit,fkMax,seedMax,adult.on,adult.revision,JSON.stringify(machine),prefs.preferences?.favorites?.join(","),prefs.preferences?.hidden?.join(","),refreshTick]);
  return{{...state,shuffle:()=>setRefreshTick(n=>n+1)}};
}}
function AnkerRecTile({{it,focusKey,onOpenGame,cellClass="ak-store-cell"}}){{
  return {sym_e}.jsx("li",{{className:cellClass,children:{sym_e}.jsx({sym_Ko},{{
    className:"ak-store-tile",
    title:it.game.title,
    image:{sym_ai}(it.game),
    adult:it.game.nsfw,
    "data-focus-key":focusKey,
    "data-game":it.game.id,
    badge:{sym_e}.jsx({sym_Ee},{{tone:"ok",dot:!1,children:`${{it.matchPct}}% match`}}),
    meta:{sym_e}.jsx("span",{{style:{{overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap",maxWidth:"160px",display:"inline-block"}},title:it.reason,children:it.reason}}),
    onClick:()=>onOpenGame(it.game.slug)
  }})}});
}}
function AnkerRecShelf({{libraryRows,revision,onOpenGame,onSeeAll,contextId="store"}}){{
  const rec=useAnkerRecs(libraryRows,revision,18,2,3);
  if(!rec.items.length)return null;
  const sub=rec.topGenres.length?`Based on ${{rec.seedCount}} games in your Library · Top taste: ${{rec.topGenres.slice(0,3).join(", ")}}`:`Based on ${{rec.seedCount}} games in your Library`;
  return {sym_e}.jsx("div",{{className:"ak-rec-wrap",children:{sym_e}.jsx({sym_da},{{
    id:`recommended-${{contextId}}`,
    title:"Recommended for you",
    aside:sub,
    onSeeAll:onSeeAll?()=>onSeeAll():void 0,
    children:rec.items.map(it=>{sym_e}.jsx(AnkerRecTile,{{it,focusKey:`${{contextId}}-rec-${{it.game.id}}`,onOpenGame}},`rec-${{it.game.id}}`))
  }})}});
}}
function AnkerRecPage({{libraryRows,revision,onOpenGame,onBack}}){{
  const rec=useAnkerRecs(libraryRows,revision,72,4,8);
  const[genreFilter,setGenreFilter]={sym_c}.useState(null);
  const[seedFilter,setSeedFilter]={sym_c}.useState("all");
  const[pcOnly,setPcOnly]={sym_c}.useState(!1);
  const filtered={sym_c}.useMemo(()=>rec.items.filter(it=>{{
    if(pcOnly&&!it.runsOk)return!1;
    if(genreFilter&&!(it.game.genres??[]).includes(genreFilter))return!1;
    if(seedFilter!=="all"&&it.seed!==seedFilter)return!1;
    return!0;
  }}),[rec.items,genreFilter,seedFilter,pcOnly]);
  const seedOpts={sym_c}.useMemo(()=>[{{value:"all",label:"All Library games"}},...rec.seeds.map(s=>({{value:s,label:`Because of ${{s}}`}}))],[rec.seeds]);
  return {sym_e}.jsxs("div",{{className:"ak-browse",children:[
    {sym_e}.jsxs("header",{{className:"ak-browse-head",children:[
      {sym_e}.jsxs("div",{{className:"ak-browse-title-row",children:[
        {sym_e}.jsx({sym_R},{{size:"sm",variant:"quiet",icon:{sym_mi},onClick:onBack,children:"Back"}}),
        {sym_e}.jsx("h1",{{className:"ak-h-page ak-browse-title",children:"Recommended for you"}}),
        {sym_e}.jsx("p",{{className:"ak-browse-count","aria-live":"polite",children:`${{filtered.length}} recommended games · Based on ${{rec.seedCount}} games in your Library`}})
      ]}}),
      {sym_e}.jsxs("div",{{className:"ak-browse-tools",children:[
        rec.seeds.length>1?{sym_e}.jsx({sym_kt},{{size:"tool",label:"Filter by Library game",hideLabel:!0,className:"ak-browse-sort",value:seedFilter,options:seedOpts,onValueChange:v=>setSeedFilter(v)}}):null,
        {sym_e}.jsx({sym_Ns},{{pressed:pcOnly,onClick:()=>setPcOnly(v=>!v),children:"Runs on this PC"}}),
        {sym_e}.jsx({sym_R},{{size:"sm",icon:{sym_Oe},className:"ak-browse-tool",onClick:rec.shuffle,children:"Shuffle picks"}})
      ]}})
    ]}}),
    rec.topGenres.length>0?{sym_e}.jsxs("div",{{className:"ak-store-intents",style:{{marginTop:"14px",marginBottom:"18px"}},role:"toolbar","aria-label":"Filter recommended genres",children:[
      {sym_e}.jsx({sym_Ns},{{pressed:genreFilter===null,onClick:()=>setGenreFilter(null),children:"All top tastes"}}),
      rec.topGenres.map(g=>{sym_e}.jsx({sym_Ns},{{pressed:genreFilter===g,onClick:()=>setGenreFilter(cur=>cur===g?null:g),children:g}},g))
    ]}}):null,
    filtered.length>0?{sym_e}.jsx("ul",{{className:"ak-browse-grid",style:{{marginTop:"16px"}},children:filtered.map(it=>{sym_e}.jsx(AnkerRecTile,{{it,cellClass:"ak-browse-cell",focusKey:`recpage-${{it.game.id}}`,onOpenGame}},`recp-${{it.game.id}}`))}}):{sym_e}.jsx({sym_St},{{icon:{sym_Wv},headingLevel:2,title:rec.loading?"Finding recommendations…":"No recommendations match those filters",actions:genreFilter||seedFilter!=="all"||pcOnly?{sym_e}.jsx({sym_R},{{onClick:()=>{{setGenreFilter(null);setSeedFilter("all");setPcOnly(!1);}},children:"Reset filters"}}):null}})
  ]}});
}}
"""

    # Step A: Insert recommendation components before Store Home (`Pw`) and add `onRecommended` prop
    patched = (
        orig_js[: pw_m.start()]
        + rec_code
        + f"function {sym_Pw}({{revision:{pw_rev},facets:{pw_facets},onBrowse:{pw_onBrowse},onRecommended:_onRec,onHeroCovered:{pw_hero},notices:{pw_notices},emptyState:{pw_empty}}}){{"
        + orig_js[pw_m.end() :]
    )

    # Step B: Inject shelf at top of Store Home shelves fragment
    shelf_frag_pat = re.compile(
        r"([A-Za-z0-9_$]+\?" + re.escape(sym_e) + r"\.jsxs\(" + re.escape(sym_e) + r"\.Fragment,\{children:\[)"
        r'([A-Za-z0-9_$]+\.length>0\?' + re.escape(sym_e) + r'\.jsx\(' + re.escape(sym_da) + r',\{id:"updated")'
    )
    if not shelf_frag_pat.search(patched):
        raise RuntimeError("Could not find Store Home 'updated' shelf insertion point.")
    patched = shelf_frag_pat.sub(
        rf'\1{sym_e}.jsx(AnkerRecShelf,{{libraryRows:{pw_ctx_var}.library,revision:{pw_rev},contextId:"home",onOpenGame:_=>{pw_ctx_var}.onOpen(_),onSeeAll:_onRec}}),\2',
        patched,
        count=1,
    )

    # Step C: Wire `view === "recommended"` inside Store wrapper (`Qw`)
    qw_view_pat = re.compile(
        r"const ([A-Za-z0-9_$]+)=([A-Za-z0-9_$]+)\.current,([A-Za-z0-9_$]+)=\1\.view===\"browse\"\|\|!([A-Za-z0-9_$]+)&&!!([A-Za-z0-9_$]+),"
    )
    qw_vm = must_match(qw_view_pat.pattern, patched, "Store wrapper view state (`Qw`)")
    q_var, ref_var, l_var, h_var, n_var = qw_vm.groups()
    patched = qw_view_pat.sub(
        f'const {q_var}={ref_var}.current,_isRec={q_var}.view==="recommended"&&!{n_var},{l_var}=!_isRec&&({q_var}.view==="browse"||!{h_var}&&!!{n_var}),',
        patched,
        count=1,
    )

    qw_ret_pat = re.compile(
        re.escape(f"{sym_e}.jsx({sym_c}.Activity,{{mode:{l_var}?\"hidden\":\"visible\",children:{sym_e}.jsx({sym_Pw},{{")
        + r"revision:([A-Za-z0-9_$]+),facets:([A-Za-z0-9_$]+),onHeroCovered:([A-Za-z0-9_$]+),notices:([A-Za-z0-9_$]+),emptyState:([A-Za-z0-9_$]+),onBrowse:([A-Za-z0-9_$]+)=>([A-Za-z0-9_$]+)\(\{name:\"store\",view:\"browse\",\.\.\.\6\?\{browse:\6\}:\{\}\},\"push\"\)\}\)\}\),("
        + re.escape(f"{sym_e}.jsx({sym_c}.Activity,{{mode:{l_var}?\"visible\":\"hidden\"")
        + r")"
    )
    # Find libraryRows & onOpen prop variable names in Qw header
    qw_hdr_m = must_match(
        r"function [A-Za-z0-9_$]+\(\{onOpen:([A-Za-z0-9_$]+),search:" + re.escape(n_var) + r"[^}]*?,library:([A-Za-z0-9_$]+),",
        patched,
        "Store wrapper props (`onOpen`, `library`)",
    )
    qw_onOpen, qw_lib = qw_hdr_m.groups()

    if not qw_ret_pat.search(patched):
        raise RuntimeError("Could not find Store wrapper Activity render block.")
    patched = qw_ret_pat.sub(
        rf'{sym_e}.jsx({sym_c}.Activity,{{mode:{l_var}||_isRec?"hidden":"visible",children:{sym_e}.jsx({sym_Pw},{{revision:\1,facets:\2,onHeroCovered:\3,notices:\4,emptyState:\5,onRecommended:()=>\7({{name:"store",view:"recommended"}},"push"),onBrowse:\6=>\7({{name:"store",view:"browse",...\6?{{browse:\6}}:{{}}}},"push")}})+""}})'.replace('+""', "")
        + rf',_isRec?{sym_e}.jsx(AnkerRecPage,{{libraryRows:{qw_lib},revision:\1,onOpenGame:{qw_onOpen},onBack:()=>\7({{name:"store"}},"push")}}):null,\8',
        patched,
        count=1,
    )

    # Step D: Route key helper (`t.name==="store"&&t.view!=="browse"?"store":null` -> `t.name==="store"&&!t.view?"store":null`)
    wl_pat = re.compile(r'([A-Za-z0-9_$]+)=>(\1)\.name==="store"&&\2\.view!=="browse"\?"store":null')
    if not wl_pat.search(patched):
        raise RuntimeError("Could not find Store route history key helper (`WL`).")
    patched = wl_pat.sub(r'\1=>\1.name==="store"&&!\1.view?"store":null', patched, count=1)

    # Step E: Library Home shelf + `onRecommended` prop
    lib_prop_pat = re.compile(
        r'onBrowse:\(\)=>([A-Za-z0-9_$]+)\("browse"\),onAccount:\(\)=>([A-Za-z0-9_$]+)\(\{name:"settings",section:"account"\}\)'
    )
    if not lib_prop_pat.search(patched):
        raise RuntimeError("Could not find Library route props in main router.")
    patched = lib_prop_pat.sub(
        r'onBrowse:()=>\1("browse"),onRecommended:()=>\2({name:"store",view:"recommended"}),onAccount:()=>\2({name:"settings",section:"account"})',
        patched,
        count=1,
    )

    # Find Collections (`FS`) inside Library component (`l2`)
    fs_m = must_match(r'function ([A-Za-z0-9_$]+)\(\{collections:[A-Za-z0-9_$]+,games:[A-Za-z0-9_$]+,hidden:', patched, "Collections component (`FS`)")
    sym_FS = fs_m.group(1)

    l2_m = must_match(
        r"function [A-Za-z0-9_$]+\(([A-Za-z0-9_$]+)\)\{const\{library:([A-Za-z0-9_$]+),collectionKey:[A-Za-z0-9_$]+,downloads:[A-Za-z0-9_$]+,installs:[A-Za-z0-9_$]+,queued:[A-Za-z0-9_$]+,queueError:[A-Za-z0-9_$]+=null,account:[A-Za-z0-9_$]+,catalogueSyncedAt:[A-Za-z0-9_$]+,context:[A-Za-z0-9_$]+,onOpenGame:([A-Za-z0-9_$]+),onPlay:[A-Za-z0-9_$]+,onDownload:[A-Za-z0-9_$]+,onInstall:[A-Za-z0-9_$]+,onDownloads:[A-Za-z0-9_$]+,onBrowse:([A-Za-z0-9_$]+),",
        patched,
        "Library page component (`l2`)",
    )
    l2_props, l2_lib, l2_open, l2_browse = l2_m.groups()

    lib_fs_pat = re.compile(
        r"(([A-Za-z0-9_$]+)\?" + re.escape(sym_e) + r"\.jsx\(" + re.escape(sym_FS) + r",\{collections:[\s\S]{100,450}?\}\):null,)"
    )
    if not lib_fs_pat.search(patched):
        raise RuntimeError("Could not find Collections render call in Library page.")
    patched = lib_fs_pat.sub(
        rf'\1\2?{sym_e}.jsx("section",{{className:"ak-lib-sec",children:{sym_e}.jsx(AnkerRecShelf,{{libraryRows:{l2_lib}.rows,revision:0,contextId:"lib",onOpenGame:slug=>{l2_open}({{slug}}),onSeeAll:()=>{l2_props}.onRecommended?{l2_props}.onRecommended():{l2_browse}()}})}}):null,',
        patched,
        count=1,
    )

    return patched


def cmd_status(exe_path: Path) -> int:
    if not exe_path.exists():
        print(f"Anker Launcher binary not found at: {exe_path}", file=sys.stderr)
        return 1
    data = exe_path.read_bytes()
    _, asset_path, data_off, data_len = locate_app_js_asset(data)
    dec = brotli.decompress(data[data_off : data_off + data_len]).decode("utf-8")
    bak_path = exe_path.with_suffix(exe_path.suffix + ".bak")
    patched = PATCH_MARKER in dec
    print(f"Binary : {exe_path}")
    print(f"Asset  : {asset_path} ({data_len:,} bytes compressed, {len(dec):,} bytes JS)")
    print(f"Backup : {'Present (' + str(bak_path) + ')' if bak_path.exists() else 'None'}")
    print(f"Status : {'PATCHED (Recommended for you active)' if patched else 'UNPATCHED (Stock)'}")
    return 0


def cmd_restore(exe_path: Path) -> int:
    bak_path = exe_path.with_suffix(exe_path.suffix + ".bak")
    if not bak_path.exists():
        print(f"No backup file found at: {bak_path}", file=sys.stderr)
        return 1
    if stop_running_launcher():
        print("Stopped running Anker Launcher.")
    shutil.copy2(bak_path, exe_path)
    print(f"Restored stock Anker Launcher from {bak_path}")
    return 0


def cmd_patch(exe_path: Path, dry_run: bool = False) -> int:
    if not exe_path.exists():
        print(f"Anker Launcher binary not found at: {exe_path}", file=sys.stderr)
        return 1

    bak_path = exe_path.with_suffix(exe_path.suffix + ".bak")

    # Always read clean stock bytes from .bak if present so re-patching updates cleanly!
    source_file = bak_path if bak_path.exists() else exe_path
    print(f"Reading base binary: {source_file}")
    data = bytearray(source_file.read_bytes())

    entry_off, asset_path, data_off, max_slot = locate_app_js_asset(data)
    orig_js = brotli.decompress(bytes(data[data_off : data_off + max_slot])).decode("utf-8")

    if PATCH_MARKER in orig_js:
        print("Binary is already patched (and no clean .bak was found). Nothing to do.")
        return 0

    print(f"Found frontend bundle: {asset_path} ({len(orig_js):,} bytes JS, slot capacity: {max_slot:,} bytes)")
    patched_js = resolve_symbols_and_patch(orig_js)
    comp = brotli.compress(patched_js.encode("utf-8"), quality=11)

    print(f"Re-compressed bundle : {len(comp):,} / {max_slot:,} bytes ({max_slot - len(comp):,} bytes spare)")
    if len(comp) > max_slot:
        raise RuntimeError(f"Compressed bundle ({len(comp)}) exceeds PE slot capacity ({max_slot}).")

    # Verify decompression roundtrip
    verify_js = brotli.decompress(comp)
    assert PATCH_MARKER.encode("utf-8") in verify_js

    if dry_run:
        print("Dry-run succeeded! All symbols resolved and Brotli payload fits cleanly.")
        return 0

    if stop_running_launcher():
        print("Stopped running Anker Launcher.")

    if not bak_path.exists():
        shutil.copy2(exe_path, bak_path)
        print(f"Saved backup to: {bak_path}")

    data[data_off : data_off + len(comp)] = comp
    data[data_off + len(comp) : data_off + max_slot] = b"\x00" * (max_slot - len(comp))
    struct.pack_into("<Q", data, entry_off + 24, len(comp))

    exe_path.write_bytes(data)
    print(f"Successfully patched: {exe_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Patch Anker Launcher with Library-Based Game Recommendations.")
    parser.add_argument("--exe", type=Path, default=default_exe_path(), help="Path to anker-launcher.exe")
    parser.add_argument("--status", action="store_true", help="Check patch status without modifying anything")
    parser.add_argument("--dry-run", action="store_true", help="Test symbol resolution and compression without writing")
    parser.add_argument("--restore", action="store_true", help="Restore original binary from .bak")
    args = parser.parse_args()

    if args.status:
        return cmd_status(args.exe)
    if args.restore:
        return cmd_restore(args.exe)
    return cmd_patch(args.exe, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
