"""Entry Timing Analysis Dashboard — Interactive deep dive into order timing.

Analyzes dry-run and live orders by local entry hour, hours-to-resolve,
lead time, city, side, and price tier. Identifies when we're burning money
(betting after outcomes are known) and optimal entry windows.

Usage:
    streamlit run dashboard_timing.py
"""

import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

import config

st.set_page_config(page_title="Entry Timing Analysis", layout="wide")
st.title("Entry Timing Analysis")

DB_PATH = config.DB_PATH

# ── Load data ───────────────────────────────────────────────────────────


@st.cache_data(ttl=3600)
def compute_peak_hours():
    """Compute actual peak temperature hour per city from station observations.

    Returns dict of city → peak local hour. Falls back to 15:00 for cities
    without station data (all observed cities peak 13:00-16:00 local).
    """
    conn = sqlite3.connect(DB_PATH)
    peak_hours = {}
    default_peak = 15  # All observed cities peak 13-16 local

    for city, cfg in config.CITIES.items():
        # Find primary station
        primary = None
        for station, scfg in cfg.get("stations", {}).items():
            if scfg.get("role") == "primary":
                primary = station
                break
        if not primary:
            peak_hours[city] = default_peak
            continue

        tz = ZoneInfo(cfg["tz"])
        rows = conn.execute(
            "SELECT obs_time, temp_f FROM station_obs_hourly "
            "WHERE station = ? AND temp_f IS NOT NULL "
            "ORDER BY obs_time DESC LIMIT 5000",
            (primary,),
        ).fetchall()

        if len(rows) < 100:
            peak_hours[city] = default_peak
            continue

        # Average temp per local hour
        hour_sums: dict[int, float] = {}
        hour_counts: dict[int, int] = {}
        for obs_time, temp_f in rows:
            try:
                if "+" in obs_time or "Z" in obs_time:
                    dt = datetime.fromisoformat(obs_time.replace("Z", "+00:00"))
                else:
                    dt = datetime.fromisoformat(obs_time).replace(tzinfo=timezone.utc)
                h = dt.astimezone(tz).hour
                hour_sums[h] = hour_sums.get(h, 0) + temp_f
                hour_counts[h] = hour_counts.get(h, 0) + 1
            except (ValueError, TypeError):
                continue

        if hour_sums:
            avg_by_hour = {h: hour_sums[h] / hour_counts[h] for h in hour_sums}
            peak_hours[city] = max(avg_by_hour, key=avg_by_hour.get)
        else:
            peak_hours[city] = default_peak

    conn.close()
    return peak_hours


@st.cache_data(ttl=300)
def load_orders():
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query(
        """
        SELECT city, ts, lead_hours, side, price, size_usd, won, pnl,
               market_date, bucket, edge, status
        FROM order_log
        WHERE resolved=1 AND pnl IS NOT NULL
          AND status IN ('dry_run', 'filled', 'partial')
    """,
        conn,
    )
    conn.close()

    if df.empty:
        return df

    peak_hours = compute_peak_hours()

    # City timezone map
    city_tz = {c: ZoneInfo(cfg["tz"]) for c, cfg in config.CITIES.items()}
    city_units = {c: cfg.get("temperature_unit", "fahrenheit") for c, cfg in config.CITIES.items()}

    # Compute local time fields
    local_hours = []
    hours_to_resolve = []
    local_dates = []
    is_us = []
    lead_labels = []
    price_tiers = []
    regions = []

    us_cities = {"NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"}

    for _, row in df.iterrows():
        city = row["city"]
        tz = city_tz.get(city, ZoneInfo("UTC"))

        # Parse timestamp
        ts_str = row["ts"]
        try:
            if "T" in ts_str:
                ts_utc = datetime.fromisoformat(ts_str).replace(tzinfo=timezone.utc)
            else:
                ts_utc = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            local_hours.append(None)
            hours_to_resolve.append(None)
            local_dates.append(None)
            is_us.append(city in us_cities)
            lead_labels.append(f"D-{row['lead_hours'] // 24}" if row["lead_hours"] else "D-0")
            price_tiers.append("Unknown")
            regions.append("US" if city in us_cities else "INTL")
            continue

        local_dt = ts_utc.astimezone(tz)
        local_hours.append(local_dt.hour)
        local_dates.append(local_dt.strftime("%Y-%m-%d"))

        # Hours to resolve: market_date @ city's actual peak temp hour (local)
        try:
            mkt_date = datetime.strptime(row["market_date"], "%Y-%m-%d")
            city_peak = peak_hours.get(city, 15)
            resolve_local = mkt_date.replace(hour=city_peak, tzinfo=tz)
            hrs = (resolve_local - local_dt).total_seconds() / 3600
            hours_to_resolve.append(round(hrs, 1))
        except (ValueError, TypeError):
            hours_to_resolve.append(None)

        is_us.append(city in us_cities)
        lh = row["lead_hours"] or 0
        lead_labels.append(f"D-{lh // 24}")

        p = row["price"] or 0
        if p < 0.10:
            price_tiers.append("Lotto (<10¢)")
        elif p <= 0.50:
            price_tiers.append("Core (10-50¢)")
        else:
            price_tiers.append("Expensive (>50¢)")

        # Region grouping
        if city in us_cities:
            regions.append("US")
        elif city_units.get(city) == "celsius" and tz.key.startswith("Asia"):
            regions.append("Asia-Pacific")
        elif city_units.get(city) == "celsius" and tz.key.startswith("Europe"):
            regions.append("Europe")
        elif city_units.get(city) == "celsius" and tz.key.startswith("Pacific"):
            regions.append("Asia-Pacific")
        else:
            regions.append("Americas-INTL")

    df["local_hour"] = local_hours
    df["hours_to_resolve"] = hours_to_resolve
    df["local_date"] = local_dates
    df["is_us"] = is_us
    df["lead"] = lead_labels
    df["price_tier"] = price_tiers
    df["region"] = regions
    df["tz_name"] = df["city"].map(
        lambda c: config.CITIES.get(c, {}).get("tz", "UTC").split("/")[-1]
    )
    df["mode"] = df["status"].apply(lambda s: "dry" if s == "dry_run" else "live")

    # Drop rows with missing local_hour
    df = df.dropna(subset=["local_hour"])
    df["local_hour"] = df["local_hour"].astype(int)

    return df


df = load_orders()

if df.empty:
    st.error("No resolved orders found.")
    st.stop()

# ── Sidebar filters ─────────────────────────────────────────────────────

st.sidebar.header("Filters")

mode_filter = st.sidebar.multiselect(
    "Mode", sorted(df["mode"].unique()), default=sorted(df["mode"].unique())
)
region_filter = st.sidebar.multiselect(
    "Region", sorted(df["region"].unique()), default=sorted(df["region"].unique())
)
city_filter = st.sidebar.multiselect(
    "City", sorted(df["city"].unique()), default=sorted(df["city"].unique())
)
lead_filter = st.sidebar.multiselect(
    "Lead", sorted(df["lead"].unique()), default=sorted(df["lead"].unique())
)
side_filter = st.sidebar.multiselect(
    "Side", sorted(df["side"].unique()), default=sorted(df["side"].unique())
)
tier_filter = st.sidebar.multiselect(
    "Price Tier", sorted(df["price_tier"].unique()), default=sorted(df["price_tier"].unique())
)

min_n = st.sidebar.slider("Min orders per group", 1, 20, 3)

fdf = df[
    (df["mode"].isin(mode_filter))
    & (df["region"].isin(region_filter))
    & (df["city"].isin(city_filter))
    & (df["lead"].isin(lead_filter))
    & (df["side"].isin(side_filter))
    & (df["price_tier"].isin(tier_filter))
].copy()

st.sidebar.markdown(f"**{len(fdf)}** orders selected of {len(df)} total")

# Show peak hours used
with st.sidebar.expander("Peak temp hours (station obs)"):
    ph = compute_peak_hours()
    for city in sorted(ph):
        src = "station" if ph[city] != 15 else "default"
        st.text(f"{city:15s} {ph[city]:02d}:00 ({src})")


# ── Helper functions ─────────────────────────────────────────────────────


def compute_kpis(group_df):
    """Compute KPIs for a group of orders."""
    n = len(group_df)
    if n == 0:
        return {}
    wins = group_df["won"].sum()
    pnl = group_df["pnl"].sum()
    wagered = group_df["size_usd"].sum()
    wr = wins / n * 100 if n else 0
    roi = pnl / wagered * 100 if wagered else 0
    gross_profit = group_df[group_df["pnl"] > 0]["pnl"].sum()
    gross_loss = abs(group_df[group_df["pnl"] < 0]["pnl"].sum())
    pf = gross_profit / gross_loss if gross_loss > 0 else float("inf")
    avg_edge = group_df["edge"].mean() * 100 if "edge" in group_df.columns else 0
    return {
        "N": n,
        "Wins": int(wins),
        "WR%": round(wr, 1),
        "P&L": round(pnl, 0),
        "Wagered": round(wagered, 0),
        "ROI%": round(roi, 1),
        "PF": round(pf, 2),
        "Avg Edge%": round(avg_edge, 1),
    }


def kpi_table(group_df, group_col):
    """Build a KPI table grouped by a column."""
    rows = []
    for val, grp in group_df.groupby(group_col):
        kpis = compute_kpis(grp)
        if kpis.get("N", 0) >= min_n:
            kpis[group_col] = val
            rows.append(kpis)
    if not rows:
        return pd.DataFrame()
    result = pd.DataFrame(rows)
    cols = [group_col] + [c for c in result.columns if c != group_col]
    return result[cols].sort_values(group_col)


# ── Tab layout ───────────────────────────────────────────────────────────

tab1, tab2, tab3, tab4, tab5 = st.tabs(
    [
        "Local Hour Analysis",
        "Hours to Resolve",
        "City Heatmaps",
        "Lead x Hour x Side",
        "Burning Money",
    ]
)

# ── Tab 1: Local Hour Analysis ──────────────────────────────────────────

with tab1:
    st.subheader("P&L by Local Entry Hour")

    hour_kpis = kpi_table(fdf, "local_hour")
    if not hour_kpis.empty:
        # Color code by ROI
        def color_roi(val):
            if val > 50:
                return "background-color: #2d6a2d; color: white"
            elif val > 0:
                return "background-color: #4a7a4a; color: white"
            elif val > -30:
                return "background-color: #7a6a4a; color: white"
            else:
                return "background-color: #6a2d2d; color: white"

        styled = hour_kpis.style.applymap(color_roi, subset=["ROI%"])
        st.dataframe(styled, use_container_width=True, hide_index=True)

        # Bar chart
        fig = go.Figure()
        fig.add_trace(
            go.Bar(
                x=hour_kpis["local_hour"],
                y=hour_kpis["P&L"],
                marker_color=["#2d6a2d" if v > 0 else "#6a2d2d" for v in hour_kpis["P&L"]],
                text=[f"${v:,.0f}" for v in hour_kpis["P&L"]],
                textposition="outside",
                hovertemplate="Hour %{x}<br>P&L: $%{y:,.0f}<br>N: %{customdata[0]}<br>WR: %{customdata[1]}%<br>ROI: %{customdata[2]}%",
                customdata=hour_kpis[["N", "WR%", "ROI%"]].values,
            )
        )
        fig.update_layout(
            title="P&L by Local Entry Hour",
            xaxis_title="Local Hour",
            yaxis_title="P&L ($)",
            xaxis=dict(dtick=1),
            height=400,
        )
        st.plotly_chart(fig, use_container_width=True)

    # Per-city breakdown
    st.subheader("Per-City Local Hour KPIs")
    selected_city = st.selectbox("Select city", sorted(fdf["city"].unique()))
    city_df = fdf[fdf["city"] == selected_city]
    tz_name = city_df["tz_name"].iloc[0] if not city_df.empty else ""
    st.caption(f"Timezone: {tz_name} | {len(city_df)} orders")

    city_hour_kpis = kpi_table(city_df, "local_hour")
    if not city_hour_kpis.empty:
        st.dataframe(city_hour_kpis, use_container_width=True, hide_index=True)

# ── Tab 2: Hours to Resolve ─────────────────────────────────────────────

with tab2:
    st.subheader("Performance by Hours Until Resolution")
    st.caption(
        "Hours from order placement to market_date @ peak temp hour (from station obs, default 15:00 local)"
    )

    resolve_df = fdf.dropna(subset=["hours_to_resolve"]).copy()
    if not resolve_df.empty:
        # Bucket hours_to_resolve
        bins = [-999, 0, 4, 8, 12, 18, 24, 36, 999]
        labels = ["< 0h (AFTER)", "0-4h", "4-8h", "8-12h", "12-18h", "18-24h", "24-36h", "36h+"]
        resolve_df["resolve_bucket"] = pd.cut(
            resolve_df["hours_to_resolve"], bins=bins, labels=labels
        )

        resolve_kpis = kpi_table(resolve_df, "resolve_bucket")
        if not resolve_kpis.empty:
            st.dataframe(resolve_kpis, use_container_width=True, hide_index=True)

            fig2 = go.Figure()
            fig2.add_trace(
                go.Bar(
                    x=resolve_kpis["resolve_bucket"].astype(str),
                    y=resolve_kpis["P&L"],
                    marker_color=["#6a2d2d" if v < 0 else "#2d6a2d" for v in resolve_kpis["P&L"]],
                    text=[
                        f"${v:,.0f}<br>N={n}"
                        for v, n in zip(resolve_kpis["P&L"], resolve_kpis["N"])
                    ],
                    textposition="outside",
                )
            )
            fig2.update_layout(
                title="P&L by Hours Until Resolution",
                xaxis_title="Hours Until Resolution (local)",
                yaxis_title="P&L ($)",
                height=400,
            )
            st.plotly_chart(fig2, use_container_width=True)

        # Scatter: hours_to_resolve vs P&L
        st.subheader("Individual Orders: Hours to Resolve vs P&L")
        fig3 = px.scatter(
            resolve_df,
            x="hours_to_resolve",
            y="pnl",
            color="region",
            symbol="lead",
            hover_data=["city", "bucket", "side", "price", "market_date"],
            title="Each dot = one order",
            labels={"hours_to_resolve": "Hours Until Resolution", "pnl": "P&L ($)"},
        )
        fig3.add_vline(x=0, line_dash="dash", line_color="red", annotation_text="Resolution")
        fig3.add_vline(x=4, line_dash="dash", line_color="orange", annotation_text="4h gate")
        fig3.add_vline(x=8, line_dash="dash", line_color="yellow", annotation_text="8h gate")
        fig3.update_layout(height=500)
        st.plotly_chart(fig3, use_container_width=True)

    # Per-lead breakdown
    st.subheader("Hours to Resolve by Lead")
    for lead in sorted(resolve_df["lead"].unique()):
        lead_df = resolve_df[resolve_df["lead"] == lead]
        lead_kpis = kpi_table(lead_df, "resolve_bucket")
        if not lead_kpis.empty:
            st.markdown(f"**{lead}** ({len(lead_df)} orders)")
            st.dataframe(lead_kpis, use_container_width=True, hide_index=True)

# ── Tab 3: City Heatmaps ────────────────────────────────────────────────

with tab3:
    st.subheader("City × Local Hour Heatmap")

    metric = st.radio("Metric", ["P&L", "ROI%", "WR%", "N", "PF"], horizontal=True)

    # Build pivot: city x local_hour
    pivot_data = []
    for (city, hour), grp in fdf.groupby(["city", "local_hour"]):
        kpis = compute_kpis(grp)
        if kpis:
            kpis["city"] = city
            kpis["local_hour"] = hour
            pivot_data.append(kpis)

    if pivot_data:
        pdf = pd.DataFrame(pivot_data)
        pivot = pdf.pivot_table(index="city", columns="local_hour", values=metric, aggfunc="first")
        pivot = pivot.reindex(columns=range(24))

        # Choose colorscale based on metric
        if metric in ["P&L", "ROI%"]:
            colorscale = "RdYlGn"
            zmid = 0
        elif metric == "PF":
            colorscale = "RdYlGn"
            zmid = 1
        else:
            colorscale = "Blues"
            zmid = None

        fig4 = go.Figure(
            data=go.Heatmap(
                z=pivot.values,
                x=[f"{h:02d}" for h in range(24)],
                y=pivot.index.tolist(),
                colorscale=colorscale,
                zmid=zmid,
                text=[[f"{v:.0f}" if pd.notna(v) else "" for v in row] for row in pivot.values],
                texttemplate="%{text}",
                hovertemplate="City: %{y}<br>Hour: %{x}<br>" + metric + ": %{z:.1f}<extra></extra>",
            )
        )
        fig4.update_layout(
            title=f"{metric} by City × Local Hour",
            xaxis_title="Local Hour",
            yaxis_title="City",
            height=max(400, len(pivot) * 28),
        )
        st.plotly_chart(fig4, use_container_width=True)

    # Region heatmap
    st.subheader("Region × Local Hour Heatmap")
    region_pivot_data = []
    for (region, hour), grp in fdf.groupby(["region", "local_hour"]):
        kpis = compute_kpis(grp)
        if kpis and kpis["N"] >= min_n:
            kpis["region"] = region
            kpis["local_hour"] = hour
            region_pivot_data.append(kpis)

    if region_pivot_data:
        rpdf = pd.DataFrame(region_pivot_data)
        rpivot = rpdf.pivot_table(
            index="region", columns="local_hour", values=metric, aggfunc="first"
        )
        rpivot = rpivot.reindex(columns=range(24))

        fig5 = go.Figure(
            data=go.Heatmap(
                z=rpivot.values,
                x=[f"{h:02d}" for h in range(24)],
                y=rpivot.index.tolist(),
                colorscale=colorscale if metric in ["P&L", "ROI%", "PF"] else "Blues",
                zmid=0 if metric in ["P&L", "ROI%"] else (1 if metric == "PF" else None),
                text=[[f"{v:.0f}" if pd.notna(v) else "" for v in row] for row in rpivot.values],
                texttemplate="%{text}",
            )
        )
        fig5.update_layout(
            title=f"{metric} by Region × Local Hour",
            xaxis_title="Local Hour",
            height=300,
        )
        st.plotly_chart(fig5, use_container_width=True)

# ── Tab 4: Lead x Hour x Side ───────────────────────────────────────────

with tab4:
    st.subheader("Lead × Local Hour × Side Breakdown")

    col1, col2 = st.columns(2)
    with col1:
        lead_sel = st.selectbox("Lead", sorted(fdf["lead"].unique()), key="lead_sel")
    with col2:
        side_sel = st.selectbox("Side", ["Both"] + sorted(fdf["side"].unique()), key="side_sel")

    sub = fdf[fdf["lead"] == lead_sel]
    if side_sel != "Both":
        sub = sub[sub["side"] == side_sel]

    st.caption(f"{len(sub)} orders | Lead={lead_sel} | Side={side_sel}")

    # Hour KPIs
    sub_kpis = kpi_table(sub, "local_hour")
    if not sub_kpis.empty:
        st.dataframe(sub_kpis, use_container_width=True, hide_index=True)

        fig6 = go.Figure()
        fig6.add_trace(
            go.Bar(
                x=sub_kpis["local_hour"],
                y=sub_kpis["ROI%"],
                marker_color=["#2d6a2d" if v > 0 else "#6a2d2d" for v in sub_kpis["ROI%"]],
                text=[f"{v:.0f}%" for v in sub_kpis["ROI%"]],
                textposition="outside",
            )
        )
        fig6.update_layout(
            title=f"ROI% by Local Hour — {lead_sel} {side_sel}",
            xaxis=dict(dtick=1),
            height=350,
        )
        st.plotly_chart(fig6, use_container_width=True)

    # City x hour for this lead/side
    st.subheader(f"City Breakdown — {lead_sel} {side_sel}")
    for city in sorted(sub["city"].unique()):
        city_sub = sub[sub["city"] == city]
        if len(city_sub) < min_n:
            continue
        city_kpis = compute_kpis(city_sub)
        tz_name = city_sub["tz_name"].iloc[0]
        roi_color = "🟢" if city_kpis["ROI%"] > 0 else "🔴"

        with st.expander(
            f"{roi_color} {city} ({tz_name}) — {city_kpis['N']} orders, ${city_kpis['P&L']:,.0f} P&L, {city_kpis['ROI%']}% ROI"
        ):
            ck = kpi_table(city_sub, "local_hour")
            if not ck.empty:
                st.dataframe(ck, use_container_width=True, hide_index=True)

# ── Tab 5: Burning Money ────────────────────────────────────────────────

with tab5:
    st.subheader("Orders Placed Near/After Resolution")
    st.caption("Orders where temperature is already known or nearly known — zero edge, pure loss")

    burn_df = fdf.dropna(subset=["hours_to_resolve"]).copy()

    # Negative hours = after resolution
    after_resolution = burn_df[burn_df["hours_to_resolve"] < 0].sort_values("hours_to_resolve")
    near_resolution = burn_df[
        (burn_df["hours_to_resolve"] >= 0) & (burn_df["hours_to_resolve"] < 6)
    ].sort_values("hours_to_resolve")

    if not after_resolution.empty:
        st.markdown("### Orders Placed AFTER Resolution")
        st.markdown(
            f"**{len(after_resolution)} orders, ${after_resolution['pnl'].sum():,.0f} P&L**"
        )
        st.dataframe(
            after_resolution[
                [
                    "city",
                    "market_date",
                    "local_hour",
                    "hours_to_resolve",
                    "lead",
                    "side",
                    "bucket",
                    "price",
                    "pnl",
                    "won",
                    "tz_name",
                ]
            ].reset_index(drop=True),
            use_container_width=True,
            hide_index=True,
        )

    if not near_resolution.empty:
        st.markdown("### Orders Placed 0-6h Before Resolution")
        st.markdown(f"**{len(near_resolution)} orders, ${near_resolution['pnl'].sum():,.0f} P&L**")
        st.dataframe(
            near_resolution[
                [
                    "city",
                    "market_date",
                    "local_hour",
                    "hours_to_resolve",
                    "lead",
                    "side",
                    "bucket",
                    "price",
                    "pnl",
                    "won",
                    "tz_name",
                ]
            ].reset_index(drop=True),
            use_container_width=True,
            hide_index=True,
        )

    # Cumulative P&L by hours_to_resolve threshold
    st.subheader("What if we gate by hours-to-resolve?")
    st.caption("Cumulative P&L if we block orders below each threshold")

    thresholds = list(range(-6, 37, 2))
    gate_results = []
    for thresh in thresholds:
        gated = burn_df[burn_df["hours_to_resolve"] >= thresh]
        blocked = burn_df[burn_df["hours_to_resolve"] < thresh]
        if len(gated) == 0:
            continue
        gate_results.append(
            {
                "Threshold (h)": thresh,
                "Orders Kept": len(gated),
                "Orders Blocked": len(blocked),
                "P&L Kept": round(gated["pnl"].sum(), 0),
                "P&L Blocked": round(blocked["pnl"].sum(), 0),
                "ROI% Kept": round(gated["pnl"].sum() / gated["size_usd"].sum() * 100, 1)
                if gated["size_usd"].sum() > 0
                else 0,
                "WR% Kept": round(gated["won"].sum() / len(gated) * 100, 1),
            }
        )

    if gate_results:
        gate_df = pd.DataFrame(gate_results)
        st.dataframe(gate_df, use_container_width=True, hide_index=True)

        fig7 = go.Figure()
        fig7.add_trace(
            go.Scatter(
                x=gate_df["Threshold (h)"],
                y=gate_df["P&L Kept"],
                mode="lines+markers",
                name="P&L (kept orders)",
                line=dict(color="green", width=2),
            )
        )
        fig7.add_trace(
            go.Scatter(
                x=gate_df["Threshold (h)"],
                y=gate_df["P&L Blocked"],
                mode="lines+markers",
                name="P&L (blocked orders)",
                line=dict(color="red", width=2, dash="dash"),
            )
        )
        fig7.add_trace(
            go.Scatter(
                x=gate_df["Threshold (h)"],
                y=gate_df["Orders Kept"],
                mode="lines+markers",
                name="Orders kept",
                yaxis="y2",
                line=dict(color="blue", width=1, dash="dot"),
            )
        )
        fig7.update_layout(
            title="Gate Analysis: P&L vs Hours-to-Resolve Threshold",
            xaxis_title="Min Hours-to-Resolve Gate",
            yaxis_title="P&L ($)",
            yaxis2=dict(title="Orders", overlaying="y", side="right"),
            height=450,
        )
        st.plotly_chart(fig7, use_container_width=True)

    # Per-region gate analysis
    st.subheader("Gate Impact by Region")
    for region in sorted(burn_df["region"].unique()):
        region_df = burn_df[burn_df["region"] == region]
        if len(region_df) < 5:
            continue
        region_gate = []
        for thresh in [0, 4, 6, 8, 12]:
            gated = region_df[region_df["hours_to_resolve"] >= thresh]
            blocked = region_df[region_df["hours_to_resolve"] < thresh]
            if len(gated) == 0:
                continue
            region_gate.append(
                {
                    "Gate": f"≥{thresh}h",
                    "Kept": len(gated),
                    "Blocked": len(blocked),
                    "P&L Kept": round(gated["pnl"].sum(), 0),
                    "P&L Blocked": round(blocked["pnl"].sum(), 0),
                    "ROI% Kept": round(gated["pnl"].sum() / gated["size_usd"].sum() * 100, 1)
                    if gated["size_usd"].sum() > 0
                    else 0,
                }
            )
        if region_gate:
            st.markdown(f"**{region}** ({len(region_df)} orders)")
            st.dataframe(pd.DataFrame(region_gate), use_container_width=True, hide_index=True)
