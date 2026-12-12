"""feedcase: Frost, fmi and smhi Extraction and Daily aggregation for CASE.

Downloads in-situ observations (MET Norway Frost v1, FMI and SMHI open data) and
writes them as CASE station files (`sourceId;lon;lat;z;value`), with the same
names and format as CASE v2.
"""

__version__ = "0.1.0"
