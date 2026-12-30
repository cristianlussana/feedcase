"""Station elevation from a DEM on a Lambert conformal grid (MEPS GMTED2010, 1 km).

The grid cell is found by projecting the station (spherical Lambert conformal conic,
parameters from the file's `projection_lcc` variable) and taking the nearest x/y;
the cell is accepted if its own lat/lon is at most `max_km` from the station.
"""

from __future__ import annotations

import math
from functools import lru_cache

import netCDF4
import numpy as np

EARTH_R_KM = 6371.0


def great_circle_km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    c = math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(dl)
    return EARTH_R_KM * math.acos(max(-1.0, min(1.0, c)))


class Dem:
    def __init__(self, path: str, max_km: float = 2.0):
        self.path = path
        self.max_km = max_km
        self.ds = netCDF4.Dataset(path)
        p = self.ds["projection_lcc"]
        if p.getncattr("grid_mapping_name") != "lambert_conformal_conic":
            raise ValueError(f"{path}: grid mapping is not lambert_conformal_conic")
        sp = np.atleast_1d(p.getncattr("standard_parallel")).astype(float)
        self.lat1 = math.radians(sp[0])
        self.lat2 = math.radians(sp[-1])
        self.lat0 = math.radians(float(p.getncattr("latitude_of_projection_origin")))
        self.lon0 = math.radians(float(p.getncattr("longitude_of_central_meridian")))
        self.R = float(p.getncattr("earth_radius")) if "earth_radius" in p.ncattrs() else 6371000.0
        t = lambda phi: math.tan(math.pi / 4 + phi / 2)
        if abs(self.lat1 - self.lat2) < 1e-12:
            self.n = math.sin(self.lat1)
        else:
            self.n = (math.log(math.cos(self.lat1) / math.cos(self.lat2))
                      / math.log(t(self.lat2) / t(self.lat1)))
        self.F = math.cos(self.lat1) * t(self.lat1) ** self.n / self.n
        self.rho0 = self.R * self.F / t(self.lat0) ** self.n
        self.x = self.ds["x"][:].astype(float)
        self.y = self.ds["y"][:].astype(float)

    def project(self, lat: float, lon: float) -> tuple[float, float]:
        phi, lam = math.radians(lat), math.radians(lon)
        rho = self.R * self.F / math.tan(math.pi / 4 + phi / 2) ** self.n
        theta = self.n * (lam - self.lon0)
        return rho * math.sin(theta), self.rho0 - rho * math.cos(theta)

    @lru_cache(maxsize=4096)
    def elevation(self, lat: float, lon: float) -> float | None:
        """Altitude of the nearest cell, or None if outside the grid / too far."""
        x, y = self.project(lat, lon)
        i = int(np.argmin(np.abs(self.x - x)))
        j = int(np.argmin(np.abs(self.y - y)))
        clat = float(self.ds["lat"][j, i])
        clon = float(self.ds["lon"][j, i])
        if great_circle_km(lat, lon, clat, clon) > self.max_km:
            return None
        z = self.ds["altitude"][j, i]
        if np.ma.is_masked(z):
            return None
        return float(z)

    def close(self) -> None:
        self.ds.close()


class DemLatLon:
    """Elevation from a regular lat/lon grid: GMTED2010 mean, 30 arc-seconds, global
    (GMTED2010_mean_30arcsec.nc4, variable `surface_altitude`, https://zenodo.org/records/14537811).
    The same source data as the MEPS grid above; for stations outside the MEPS domain."""

    def __init__(self, path: str, max_km: float = 2.0):
        self.path, self.max_km = path, max_km
        self.ds = netCDF4.Dataset(path)
        self.z = next(v for v in self.ds.variables.values()
                      if getattr(v, "standard_name", "") == "surface_altitude")
        self.lat = np.asarray(self.ds["lat"][:], dtype=float)
        self.lon = np.asarray(self.ds["lon"][:], dtype=float)

    @lru_cache(maxsize=4096)
    def elevation(self, lat: float, lon: float) -> float | None:
        j = int(np.argmin(np.abs(self.lat - lat)))
        i = int(np.argmin(np.abs((self.lon - lon + 180.0) % 360.0 - 180.0)))
        if great_circle_km(lat, lon, float(self.lat[j]), float(self.lon[i])) > self.max_km:
            return None
        z = self.z[j, i]
        return None if np.ma.is_masked(z) else float(z)

    def close(self) -> None:
        self.ds.close()


class DemChain:
    """The first DEM that covers the station."""

    def __init__(self, *dems):
        self.dems = dems

    def elevation(self, lat: float, lon: float) -> float | None:
        for d in self.dems:
            z = d.elevation(lat, lon)
            if z is not None:
                return z
        return None
