"""Upload history & versions per site × month. Admins can roll back to a previous version."""
import pandas as pd
import streamlit as st

from core import ingest as ing
from core.ui import STATUS_BADGE, excel_download, require, sites_for
from db import models as m
from db import repo
from db.engine import session_scope

user = require("upload_history")
sites = sites_for(user)
st.title("Upload history")
st.caption("Every upload per site and month: its status, who sent it and who reviewed it. Newest first.")

with session_scope() as s:
    df = repo.upload_sites(s, sites)
if df.empty:
    st.info("No uploads yet.")
    st.stop()

STATUS_TEXT = {"PENDING": "Waiting for approval", "PUBLISHED": "Published (in use)", "REJECTED": "Rejected",
               "SUPERSEDED": "Replaced by a newer version"}
df = df.assign(month_txt=pd.to_datetime(df["month"]).dt.strftime("%b %Y"))
c1, c2, c3 = st.columns(3)
site_f = c1.multiselect("Site", sorted(df["site"].unique()), placeholder="All sites")
month_f = c2.multiselect("Month", list(dict.fromkeys(df.sort_values("month", ascending=False)["month_txt"])),
                         placeholder="All months")
status_f = c3.multiselect("Status", list(STATUS_BADGE), format_func=lambda x: STATUS_TEXT.get(x, x),
                          placeholder="All statuses")
v = df
if site_f:
    v = v[v["site"].isin(site_f)]
if month_f:
    v = v[v["month_txt"].isin(month_f)]
if status_f:
    v = v[v["status"].isin(status_f)]
v = v.sort_values("uploaded_at", ascending=False)

table = pd.DataFrame({
    "Uploaded": pd.to_datetime(v["uploaded_at"]).dt.tz_convert("Asia/Jakarta").dt.strftime("%d %b %Y %H:%M"),
    "Site": v["site"], "Month": v["month_txt"],
    "Status": v["status"].map(lambda x: STATUS_TEXT.get(x, x)) + v["auto_approved"].map(
        {True: " · auto-approved"}).fillna(""),
    "By": v["uploader"], "File": v["filename"], "Comment": v["comment"],
    "Critical data issues": v["dq_summary"].map(lambda d: (d or {}).get("critical", 0)),
    "Upload #": v["upload_id"],
})
st.dataframe(table, hide_index=True, width="stretch")
excel_download(table, "upload_history.xlsx")

if user.is_admin:
    st.subheader("Roll back")
    sup = v[v["status"] == ing.SUPERSEDED]
    if sup.empty:
        st.caption("No previous (SUPERSEDED) versions to restore.")
    else:
        opts = {int(r.id): f"#{r.id} · {r.site} · {pd.Timestamp(r.month):%Y-%m} · upload #{r.upload_id} ({r.filename})"
                for r in sup.itertuples()}
        pick = st.selectbox("Restore version", list(opts), format_func=opts.get)
        if st.button("Roll back to this version"):
            with session_scope() as s:
                ing.rollback(s, s.get(m.UploadSite, pick), user.id, user.username)
            st.success("Version restored as PUBLISHED.")
            st.rerun()
