"""Seasonal bias correction features.

Provides hemisphere-aware equinox feature for OLS and XGBoost models.
"""

import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402

# Equinox day-of-year offsets
_NH_EQUINOX_DOY = 79  # March 20
_SH_EQUINOX_DOY = 263  # September 20


def days_since_equinox(city: str, date: str | datetime) -> float:
    """Compute hemisphere-aware days since nearest spring equinox.

    Returns a continuous seasonal position feature:
      NH: day_of_year - 79  (Mar 20 = 0, Jun 21 = +93, Dec 21 = -89)
      SH: day_of_year - 263 (Sep 20 = 0, Dec 21 = +92, Jun 21 = -89)
      EQ: 0.0 (no seasonal signal)

    The feature captures the seasonal warming/cooling ramp.
    Positive = warming side of year, negative = cooling side.
    """
    if isinstance(date, str):
        date = datetime.strptime(date, "%Y-%m-%d")

    doy = date.timetuple().tm_yday
    hemi = config.CITY_HEMISPHERE.get(city, "NH")

    if hemi == "NH":
        return float(doy - _NH_EQUINOX_DOY)
    elif hemi == "SH":
        return float(doy - _SH_EQUINOX_DOY)
    else:  # EQ
        return 0.0
