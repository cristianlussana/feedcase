"""Geography for the monitor maps: cartopy base map from a local Natural Earth copy
(never downloaded at run time), the Norwegian fylker (2024) and the share of land
area per elevation band from the 1 km DEM (hypsometry, cached)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("feedcase.monitor")

EXTENT = (3.0, 33.0, 53.5, 71.5)       # lon0, lon1, lat0, lat1
NORDIC = {"NOR": "Norway", "SWE": "Sweden", "FIN": "Finland", "DNK": "Denmark"}
# [eu] nation folder -> Natural Earth NAME where the two differ
NE_NAME = {"uk": "United Kingdom"}


def area_km2(geom) -> float:
    """Area of a lon/lat polygon in an equal-area projection (ETRS89-LAEA, EPSG:3035)."""
    import shapely
    from pyproj import Transformer
    t = Transformer.from_crs("EPSG:4326", "EPSG:3035", always_xy=True)
    return shapely.transform(geom, lambda xy: np.column_stack(t.transform(xy[:, 0], xy[:, 1]))).area / 1e6
BANDS = [0, 100, 300, 500, 800, 1200]


def band_labels(bands: list[float]) -> list[str]:
    out = [f"{int(a)}–{int(b)}" for a, b in zip(bands[:-1], bands[1:])]
    return out + [f">{int(bands[-1])}"]


def to_band(z, bands: list[float]) -> pd.Categorical:
    """Elevation (m) -> band label; below the first edge goes into the first band, NA stays NA."""
    z = pd.to_numeric(pd.Series(z), errors="coerce")
    labels = band_labels(bands)
    idx = np.searchsorted(np.asarray(bands[1:], float), z.to_numpy(float), side="right")
    cat = pd.Categorical([labels[i] if np.isfinite(v) else None for i, v in zip(idx, z)],
                         categories=labels, ordered=True)
    return cat


@dataclass
class Fylke:
    nr: str
    name: str
    geom: object
    area_km2: float


@dataclass
class Geo:
    ne_dir: Path | None = None
    fylker: list[Fylke] = field(default_factory=list)
    _shapes: dict = field(default_factory=dict)

    # -------------------------------------------------- Natural Earth (local only)
    def ne_file(self, res: str, cat: str, name: str) -> Path | None:
        if self.ne_dir is None:
            return None
        p = self.ne_dir / "shapefiles" / "natural_earth" / cat / f"ne_{res}_{name}.shp"
        return p if p.is_file() else None

    def _geoms(self, res, cat, name):
        key = (res, cat, name)
        if key not in self._shapes:
            p = self.ne_file(res, cat, name)
            if p is None:
                self._shapes[key] = None
            else:
                import cartopy.io.shapereader as shp
                from shapely.geometry import box
                bb = box(-35.0, 25.0, 60.0, 82.0)       # Nordic maps and the Europe section
                self._shapes[key] = [g for g in shp.Reader(str(p)).geometries() if g.intersects(bb)]
        return self._shapes[key]

    def countries(self) -> dict[str, object]:
        p = self.ne_file("10m", "cultural", "admin_0_countries")
        if p is None:
            return {}
        import cartopy.io.shapereader as shp
        out = {}
        for r in shp.Reader(str(p)).records():
            a3 = r.attributes.get("ADM0_A3")
            if a3 in NORDIC:
                out[NORDIC[a3]] = r.geometry
        return out

    def countries_by_name(self, names) -> dict[str, object]:
        """Natural Earth country shapes for nation folder names (italy, lithuania, uk, ...)."""
        p = self.ne_file("10m", "cultural", "admin_0_countries")
        if p is None:
            return {}
        import cartopy.io.shapereader as shp
        want = {NE_NAME.get(n, n.title()).lower(): n for n in names}
        out = {}
        for r in shp.Reader(str(p)).records():
            nm = str(r.attributes.get("NAME", "")).lower()
            if nm in want:
                g = r.geometry
                if want[nm] == "france":               # without the overseas departments (area, map extent)
                    from shapely.geometry import box
                    g = g.intersection(box(-6.0, 41.0, 10.0, 51.5))
                out[want[nm]] = g
        return out

    # -------------------------------------------------- maps
    @staticmethod
    def projection():
        import cartopy.crs as ccrs
        return ccrs.LambertConformal(central_longitude=15, central_latitude=63,
                                     standard_parallels=(63, 63))

    def map_axes(self, fig, *args, extent=EXTENT):
        """A cartopy GeoAxes with land, sea, lakes, borders and (Norway) fylke lines."""
        import cartopy.crs as ccrs
        from cartopy.feature import ShapelyFeature
        pc = ccrs.PlateCarree()
        ax = fig.add_subplot(*args, projection=self.projection())
        ax.set_extent(extent, crs=pc)
        ax.set_facecolor("#e8f1fb")
        land = self._geoms("10m", "physical", "land")
        if land:
            ax.add_feature(ShapelyFeature(land, pc), facecolor="#f4f2ee", edgecolor="none", zorder=0)
        lakes = self._geoms("10m", "physical", "lakes")
        if lakes:
            ax.add_feature(ShapelyFeature(lakes, pc), facecolor="#e8f1fb", edgecolor="none", zorder=0.5)
        if self.fylker:
            ax.add_feature(ShapelyFeature([f.geom for f in self.fylker], pc), facecolor="none",
                           edgecolor="#c9c4bb", linewidth=0.4, zorder=1)
        borders = self._geoms("10m", "cultural", "admin_0_boundary_lines_land")
        if borders:
            ax.add_feature(ShapelyFeature(borders, pc), facecolor="none", edgecolor="#8a8a8a",
                           linewidth=0.7, zorder=1.2)
        coast = self._geoms("10m", "physical", "coastline")
        if coast:
            ax.add_feature(ShapelyFeature(coast, pc), facecolor="none", edgecolor="#8a8a8a",
                           linewidth=0.4, zorder=1.2)
        gl = ax.gridlines(draw_labels=True, linewidth=0.3, color="#bbbbbb", x_inline=False,
                          y_inline=False)
        gl.top_labels = gl.right_labels = False
        gl.xlabel_style = gl.ylabel_style = {"size": 8, "color": "#666666"}
        return ax

    # -------------------------------------------------- fylker
    def fylke_of(self, lon, lat, tol_deg: float = 0.05) -> list[str | None]:
        """Fylke name of each point (nearest fylke within tol_deg for coastal points)."""
        if not self.fylker:
            return [None] * len(lon)
        import shapely
        lon = np.asarray(lon, float); lat = np.asarray(lat, float)
        out = np.full(len(lon), None, dtype=object)
        for f in self.fylker:
            hit = shapely.contains_xy(f.geom, lon, lat) & (out == None)  # noqa: E711
            out[hit] = f.name
        miss = np.where(out == None)[0]  # noqa: E711
        if len(miss):
            pts = shapely.points(lon[miss], lat[miss])
            for k, p in zip(miss, pts):
                if not np.isfinite(lon[k]) or not np.isfinite(lat[k]):
                    continue
                d = [f.geom.distance(p) for f in self.fylker]
                j = int(np.argmin(d))
                if d[j] <= tol_deg:
                    out[k] = self.fylker[j].name
        return list(out)

    def norway(self):
        if self.fylker:
            import shapely
            return shapely.union_all([f.geom for f in self.fylker])
        return self.countries().get("Norway")


def load_fylker(path: str | Path | None) -> list[Fylke]:
    if not path or not Path(path).is_file():
        return []
    import cartopy.io.shapereader as shp
    out = []
    for r in shp.Reader(str(path)).records():
        a = r.attributes
        name = str(a.get("fylkesnavn", a.get("navn", "?"))).split(" - ")[0]
        area = float(a.get("SHAPE_Area", 0) or 0) / 1e6
        if not area:
            area = float("nan")
        out.append(Fylke(str(a.get("fylkesnumm", "")), name, r.geometry, area))
    return sorted(out, key=lambda f: f.nr)


def load_geo(ne_dir: str | None, fylker_shp: str | None) -> Geo:
    ne = Path(ne_dir) if ne_dir and Path(ne_dir).is_dir() else None
    if ne_dir and ne is None:
        log.warning("monitor: Natural Earth folder %s not found, maps without coastlines", ne_dir)
    return Geo(ne_dir=ne, fylker=load_fylker(fylker_shp))


def hypsometry(dem_file: str | None, regions: dict[str, object], bands: list[float],
               cache: Path) -> pd.DataFrame:
    """Share of land area (DEM cells) per elevation band inside each region; cached in
    `cache` (delete it to recompute). Columns region;band;share."""
    if cache.is_file():
        df = pd.read_csv(cache, sep=";")
        if set(df["region"]) >= set(regions) and list(df["band"].unique()) == band_labels(bands):
            return df
    if not dem_file or not Path(dem_file).is_file() or not regions:
        return pd.DataFrame(columns=["region", "band", "share"])
    import netCDF4
    import shapely
    with netCDF4.Dataset(dem_file) as ds:
        lat = np.asarray(ds["lat"][:], float).ravel()
        lon = np.asarray(ds["lon"][:], float).ravel()
        alt = np.ma.filled(ds["altitude"][:].astype(float), np.nan).ravel()
    rows = []
    for name, geom in regions.items():
        shapely.prepare(geom)
        inside = shapely.contains_xy(geom, lon, lat) & np.isfinite(alt)
        b = to_band(alt[inside], bands)
        share = pd.Series(b).value_counts(normalize=True).reindex(band_labels(bands), fill_value=0)
        rows += [(name, k, float(v)) for k, v in share.items()]
    df = pd.DataFrame(rows, columns=["region", "band", "share"])
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_name(cache.name + ".part")
    df.to_csv(tmp, sep=";", index=False)
    tmp.replace(cache)
    return df
