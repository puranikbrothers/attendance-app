import streamlit as st
import gspread
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload
import pandas as pd
from PIL import Image
import io, base64, hashlib, math, calendar
from datetime import datetime, date, time, timedelta
import pytz
from streamlit_js_eval import get_geolocation

st.set_page_config(page_title="Staff Attendance App", page_icon="📋", layout="centered")
IST = pytz.timezone("Asia/Kolkata")
SHEET_NAME = "Attendance_App_DB"
SALT = "ATT_SECURE_2026"

SCHEMAS = {
    "Users": ["Emp_ID", "Name", "Password", "Role", "Manager_ID", "Shift_Start", "Active"],
    "Attendance": ["Date", "Emp_ID", "Name", "In_Time", "Out_Time", "Work_Hours", "In_Site", "Out_Site", "In_Location", "Out_Location", "In_Photo", "Out_Photo", "Status", "Work_Note"],
    "Regularization": ["Req_ID", "Emp_ID", "Name", "Manager_ID", "Target_Date", "In_Time", "Out_Time", "Reason", "Status", "Manager_Remark", "Applied_On"],
    "Leaves": ["Leave_ID", "Emp_ID", "Name", "Manager_ID", "From_Date", "To_Date", "Days", "Leave_Type", "Reason", "Status", "Manager_Remark", "Applied_On"],
    "Sites": ["Site_ID", "Site_Name", "Latitude", "Longitude", "Radius_Meters", "Active"],
    "Holidays": ["Date", "Occasion"],
    "Settings": ["Setting_Key", "Setting_Value"],
}

DEF_CFG = [
    ["Punch_In_Camera", "ON"], ["Punch_Out_Camera", "OFF"], ["GPS_Required", "ON"],
    ["Geo_Fencing", "OFF"], ["Grace_Minutes", "15"], ["Half_Day_Hours", "4.0"],
    ["Weekly_Off", "Sunday"], ["Drive_Folder_ID", ""],
]

@st.cache_resource
def get_clients():
    scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
    creds = Credentials.from_service_account_info(dict(st.secrets["gcp_service_account"]), scopes=scopes)
    return gspread.authorize(creds), build("drive", "v3", credentials=creds)

def now_ist():
    return datetime.now(IST)

def get_tok(uid, pwd):
    return hashlib.sha256(f"{uid.strip().upper()}:{pwd.strip()}:{SALT}".encode()).hexdigest()[:20]

def calc_dist(lat1, lon1, lat2, lon2):
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return round(2 * R * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 1)

@st.cache_resource
def init_db():
    gc, _ = get_clients()
    sh = gc.open(SHEET_NAME)
    for tab, cols in SCHEMAS.items():
        try:
            ws = sh.worksheet(tab)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=tab, rows=1000, cols=18)
        if not ws.row_values(1):
            ws.append_row(cols)
            if tab == "Users":
                ws.append_row(["ADMIN01", "System Admin", "admin123", "Admin", "ADMIN01", "09:30", "Yes"])
            elif tab == "Sites":
                ws.append_row(["SITE01", "Main Office", "21.0970", "81.0300", "200", "Yes"])
            elif tab == "Settings":
                ws.append_rows(DEF_CFG)
    return True

@st.cache_data(ttl=12)
def load_db():
    gc, _ = get_clients()
    sh = gc.open(SHEET_NAME)
    return {tab: sh.worksheet(tab).get_all_records() for tab in SCHEMAS}

def ws_of(tab):
    gc, _ = get_clients()
    return gc.open(SHEET_NAME).worksheet(tab)

def add_row(tab, d):
    ws = ws_of(tab)
    hdr = ws.row_values(1)
    ws.append_row([d.get(h, "") for h in hdr])
    load_db.clear()

def upd_row(tab, r_idx, d):
    ws = ws_of(tab)
    hdr = ws.row_values(1)
    for k, v in d.items():
        if k in hdr:
            ws.update_cell(r_idx, hdr.index(k) + 1, v)
    load_db.clear()

def save_photo(img_buf, fname, folder_id, drv):
    if not img_buf:
        return "No Photo"
    img = Image.open(img_buf).convert("RGB")
    img.thumbnail((220, 220))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=50)
    raw = buf.getvalue()
    if folder_id:
        try:
            media = MediaIoBaseUpload(io.BytesIO(raw), mimetype="image/jpeg")
            f = drv.files().create(body={"name": fname, "parents": [folder_id]}, media_body=media, fields="id, webViewLink").execute()
            drv.permissions().create(fileId=f["id"], body={"type": "anyone", "role": "reader"}).execute()
            return f.get("webViewLink", "")
        except Exception:
            pass
    return f"data:image/jpeg;base64,{base64.b64encode(raw).decode()}"

def show_photo(val, label):
    if not val or "No Photo" in str(val):
        st.caption(f"{label}: Photo nahi li gayi")
    elif str(val).startswith("http"):
        st.markdown(f"**{label}:** [Drive Photo Dekhein]({val})")
    elif str(val).startswith("data:image"):
        st.caption(label)
        st.image(val, width=170)

def nearest_site(lat, lon, sites):
    res = []
    for s in sites:
        if str(s.get("Active", "Yes")).lower() == "yes":
            try:
                d = calc_dist(lat, lon, float(s["Latitude"]), float(s["Longitude"]))
                rad = float(s.get("Radius_Meters", 200))
                res.append({"name": s["Site_Name"], "dist": d, "rad": rad, "ok": d <= rad})
            except Exception:
                pass
    return sorted(res, key=lambda x: x["dist"])[0] if res else None

def build_summary(yr, mo, db, cfg):
    today = now_ist().date()
    s_dt, e_dt = date(yr, mo, 1), min(date(yr, mo, calendar.monthrange(yr, mo)[1]), today)
    wk_off = cfg.get("Weekly_Off", "Sunday")
    hols = {str(h["Date"]).strip() for h in db["Holidays"]}
    lv_map, att_map = {}, {}
    for l in db["Leaves"]:
        if l.get("Status") == "Approved":
            try:
                c, end = datetime.strptime(str(l["From_Date"]), "%Y-%m-%d").date(), datetime.strptime(str(l["To_Date"]), "%Y-%m-%d").date()
                while c <= end:
                    lv_map[(str(l["Emp_ID"]).upper(), c.strftime("%Y-%m-%d"))] = True
                    c += timedelta(days=1)
            except Exception:
                pass
    for a in db["Attendance"]:
        att_map[(str(a["Emp_ID"]).upper(), str(a["Date"]).strip())] = str(a.get("Status", "Present"))

    rows = []
    for u in db["Users"]:
        if str(u.get("Active", "Yes")).lower() != "yes":
            continue
        uid = str(u["Emp_ID"]).upper()
        p = lt = hf = rg = lv = off = ab = 0
        c = s_dt
        while c <= e_dt:
            ds = c.strftime("%Y-%m-%d")
            st_v = att_map.get((uid, ds))
            if st_v:
                if "Regularized" in st_v: rg += 1
                elif "Half" in st_v: hf += 1
                elif "Late" in st_v: lt += 1
                else: p += 1
            elif (uid, ds) in lv_map: lv += 1
            elif c.strftime("%A") == wk_off or ds in hols: off += 1
            else: ab += 1
            c += timedelta(days=1)
        rows.append({
            "Emp_ID": uid, "Name": u["Name"], "Present": p, "Late": lt, "Half_Day": hf,
            "Regularized": rg, "Leave": lv, "WeekOff_Hol": off, "Absent": ab,
            "Payable_Days": p + lt + rg + lv + off + (0.5 * hf)
        })
    return pd.DataFrame(rows)

# --- INIT & LOGIN ---
try:
    _, drv = get_clients()
    init_db()
    db = load_db()
except Exception as e:
    st.error(f"Google Sheet connection error: {e}")
    st.stop()

if "user" not in st.session_state:
    st.session_state["user"] = None

if not st.session_state["user"]:
    q_u, q_t = st.query_params.get("uid", "").upper(), st.query_params.get("tok", "")
    for u in db["Users"]:
        if str(u["Emp_ID"]).upper() == q_u and get_tok(q_u, str(u["Password"])) == q_t and str(u.get("Active", "Yes")).lower() == "yes":
            st.session_state["user"] = u
            break

if not st.session_state["user"]:
    st.title("📋 Staff Attendance Portal")
    with st.form("login"):
        uid_in = st.text_input("Employee ID (e.g. ADMIN01)").strip().upper()
        pwd_in = st.text_input("Password", type="password").strip()
        if st.form_submit_button("Login Karein", use_container_width=True, type="primary"):
            usr = next((u for u in db["Users"] if str(u["Emp_ID"]).upper() == uid_in and str(u["Password"]) == pwd_in), None)
            if usr and str(usr.get("Active", "Yes")).lower() == "yes":
                st.session_state["user"] = usr
                st.query_params.update({"uid": uid_in, "tok": get_tok(uid_in, pwd_in)})
                st.rerun()
            else:
                st.error("Galat ID/Password ya Account Inactive hai.")
    st.stop()

user = st.session_state["user"]
uid, uname, role = str(user["Emp_ID"]).upper(), user["Name"], user["Role"]
mgr_id, shift = str(user.get("Manager_ID", "ADMIN01")).upper(), str(user.get("Shift_Start", "09:30"))
cfg = {r["Setting_Key"]: str(r["Setting_Value"]) for r in db["Settings"]}

c1, c2 = st.columns([3, 1])
c1.subheader(f"Namaste, {uname}")
c1.caption(f"ID: {uid} | Role: {role} | Shift: {shift}")
if c2.button("Logout", use_container_width=True):
    st.session_state["user"] = None
    st.query_params.clear()
    st.rerun()

tab_names = ["📍 Punch In/Out", "📝 Regularize & Leave", "👤 Profile & Holidays"]
if role in ["Manager", "Admin"]: tab_names.append("✅ Approvals")
if role == "Admin": tab_names.append("⚙️ Admin Panel")
tabs = st.tabs(tab_names)

# --- TAB 1: PUNCH IN/OUT ---
with tabs[0]:
    now = now_ist()
    t_date, t_time = now.strftime("%Y-%m-%d"), now.strftime("%H:%M:%S")
    st.info(f"📅 **{now.strftime('%d-%b-%Y (%A)')}** | ⏰ **{now.strftime('%I:%M %p')}**")

    loc = get_geolocation()
    lat = lon = site = None
    map_url = "No GPS"
    if isinstance(loc, dict) and "coords" in loc:
        lat, lon = round(loc["coords"]["latitude"], 6), round(loc["coords"]["longitude"], 6)
        map_url = f"https://www.google.com/maps?q={lat},{lon}"
        site = nearest_site(lat, lon, db["Sites"])
        if site:
            msg = f"📍 Nearest Site: **{site['name']}** ({site['dist']}m / Limit {int(site['rad'])}m)"
            (st.success(msg) if (cfg.get("Geo_Fencing") != "ON" or site["ok"]) else st.error(f"{msg} — Radius se bahar!"))
        else:
            st.success(f"📍 GPS Ready: `{lat}, {lon}`")
    elif cfg.get("GPS_Required") == "ON" or cfg.get("Geo_Fencing") == "ON":
        st.warning("📍 GPS Location fetch ho rahi hai... Location 'Allow' karein.")
        if st.button("🔄 Refresh GPS"): st.rerun()

    rec_idx, rec = next(((i, r) for i, r in enumerate(db["Attendance"], 2) if r["Date"] == t_date and str(r["Emp_ID"]).upper() == uid), (None, None))

    if not rec:
        cam_on = cfg.get("Punch_In_Camera") == "ON"
        pic = st.camera_input("📸 Punch-In Selfie lein") if cam_on else None
        if st.button("🟢 PUNCH IN KAREIN", use_container_width=True, type="primary"):
            if cam_on and not pic: st.error("Selfie lena zaroori hai!")
            elif (cfg.get("GPS_Required") == "ON" or cfg.get("Geo_Fencing") == "ON") and not lat: st.error("GPS Location zaroori hai!")
            elif cfg.get("Geo_Fencing") == "ON" and site and not site["ok"]: st.error("Aap approved site radius se bahar hain!")
            else:
                st_val = "Present"
                try:
                    sh_h, sh_m = map(int, shift.split(":"))
                    if (now.hour * 60 + now.minute) > (sh_h * 60 + sh_m + int(float(cfg.get("Grace_Minutes", 15)))): st_val = "Late"
                except Exception: pass
                p_url = save_photo(pic, f"{t_date}_{uid}_IN.jpg", cfg.get("Drive_Folder_ID", ""), drv) if cam_on else "No Photo (Disabled)"
                add_row("Attendance", {"Date": t_date, "Emp_ID": uid, "Name": uname, "In_Time": t_time, "In_Site": f"{site['name']} ({site['dist']}m)" if site else "GPS", "In_Location": map_url, "In_Photo": p_url, "Status": st_val})
                st.success(f"✅ Punch-In Ho Gaya ({t_time} - {st_val})")
                st.rerun()

    elif not str(rec.get("Out_Time", "")).strip():
        st.success(f"✅ Punch-In: **{rec['In_Time']}** ({rec['Status']})")
        cam_on = cfg.get("Punch_Out_Camera") == "ON"
        pic = st.camera_input("📸 Punch-Out Selfie lein") if cam_on else None
        note = st.text_area("📝 Daily Work Note (Aaj kya kaam kiya)")
        if st.button("🔴 PUNCH OUT KAREIN", use_container_width=True, type="primary"):
            if cam_on and not pic: st.error("Selfie lena zaroori hai!")
            elif (cfg.get("GPS_Required") == "ON" or cfg.get("Geo_Fencing") == "ON") and not lat: st.error("GPS Location zaroori hai!")
            elif cfg.get("Geo_Fencing") == "ON" and site and not site["ok"]: st.error("Aap approved site radius se bahar hain!")
            else:
                hrs, f_st = 0.0, rec["Status"]
                try:
                    hrs = round(max(0.0, (datetime.strptime(f"{t_date} {t_time}", "%Y-%m-%d %H:%M:%S") - datetime.strptime(f"{t_date} {rec['In_Time']}", "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600), 2)
                    if hrs < float(cfg.get("Half_Day_Hours", 4.0)): f_st = "Half-Day"
                except Exception: pass
                p_url = save_photo(pic, f"{t_date}_{uid}_OUT.jpg", cfg.get("Drive_Folder_ID", ""), drv) if cam_on else "No Photo (Disabled)"
                upd_row("Attendance", rec_idx, {"Out_Time": t_time, "Work_Hours": hrs, "Out_Site": f"{site['name']} ({site['dist']}m)" if site else "GPS", "Out_Location": map_url, "Out_Photo": p_url, "Status": f_st, "Work_Note": note.strip()})
                st.success(f"✅ Punch-Out Complete ({hrs} hrs - {f_st})")
                st.rerun()
    else:
        st.success(f"🎉 Aaj ki Attendance Poori! In: **{rec['In_Time']}** | Out: **{rec['Out_Time']}** | Hours: **{rec.get('Work_Hours','-')}** ({rec['Status']})")

# --- TAB 2: REGULARIZE, LEAVE & HISTORY ---
with tabs[1]:
    st1, st2, st3 = st.tabs(["⏱️ Missed Punch", "🌴 Leave Apply", "📊 History"])
    with st1:
        with st.form("reg_f"):
            td = st.date_input("Tarikh", value=now_ist().date())
            c1, c2 = st.columns(2)
            ti, to = c1.time_input("In-Time", time(9, 30)), c2.time_input("Out-Time", time(18, 0))
            rsn = st.text_area("Kaaran")
            if st.form_submit_button("Request Bhejein", use_container_width=True) and rsn.strip():
                add_row("Regularization", {"Req_ID": f"REG-{now_ist().strftime('%H%M%S')}", "Emp_ID": uid, "Name": uname, "Manager_ID": mgr_id, "Target_Date": str(td), "In_Time": ti.strftime("%H:%M:%S"), "Out_Time": to.strftime("%H:%M:%S"), "Reason": rsn.strip(), "Status": "Pending", "Applied_On": now_ist().strftime("%Y-%m-%d %H:%M")})
                st.success("✅ Request bhej di gayi!")
                st.rerun()
        my_r = [r for r in db["Regularization"] if str(r["Emp_ID"]).upper() == uid]
        if my_r: st.dataframe(pd.DataFrame(my_r)[["Target_Date", "In_Time", "Out_Time", "Status", "Manager_Remark"]].iloc[::-1], use_container_width=True, hide_index=True)

    with st2:
        with st.form("lv_f"):
            lt = st.selectbox("Leave Type", ["Casual Leave (CL)", "Sick Leave (SL)", "Earned Leave (EL)", "Half-Day Leave"])
            c1, c2 = st.columns(2)
            fd, tod = c1.date_input("From", now_ist().date()), c2.date_input("To", now_ist().date())
            lrsn = st.text_area("Chhutti ka Kaaran")
            if st.form_submit_button("Leave Apply Karein", use_container_width=True) and lrsn.strip() and tod >= fd:
                dys = 0.5 if "Half-Day" in lt else (tod - fd).days + 1
                add_row("Leaves", {"Leave_ID": f"LV-{now_ist().strftime('%H%M%S')}", "Emp_ID": uid, "Name": uname, "Manager_ID": mgr_id, "From_Date": str(fd), "To_Date": str(tod), "Days": dys, "Leave_Type": lt, "Reason": lrsn.strip(), "Status": "Pending", "Applied_On": now_ist().strftime("%Y-%m-%d %H:%M")})
                st.success("✅ Leave request bhej di gayi!")
                st.rerun()
        my_l = [l for l in db["Leaves"] if str(l["Emp_ID"]).upper() == uid]
        if my_l: st.dataframe(pd.DataFrame(my_l)[["From_Date", "To_Date", "Days", "Leave_Type", "Status", "Manager_Remark"]].iloc[::-1], use_container_width=True, hide_index=True)

    with st3:
        my_a = [a for a in db["Attendance"] if str(a["Emp_ID"]).upper() == uid]
        if my_a: st.dataframe(pd.DataFrame(my_a)[["Date", "In_Time", "Out_Time", "Work_Hours", "Status", "Work_Note"]].iloc[::-1], use_container_width=True, hide_index=True)

# --- TAB 3: PROFILE & HOLIDAYS ---
with tabs[2]:
    st.info(f"🗓️ **Weekly Off:** Har **{cfg.get('Weekly_Off', 'Sunday')}**")
    if db["Holidays"]: st.dataframe(pd.DataFrame(db["Holidays"]), use_container_width=True, hide_index=True)
    with st.form("pwd_f"):
        op = st.text_input("Purana Password", type="password")
        np = st.text_input("Naya Password", type="password")
        if st.form_submit_button("Password Badlein", use_container_width=True):
            if op == str(user["Password"]) and len(np) >= 4:
                u_idx = next(i for i, u in enumerate(db["Users"], 2) if str(u["Emp_ID"]).upper() == uid)
                upd_row("Users", u_idx, {"Password": np.strip()})
                st.session_state["user"]["Password"] = np.strip()
                st.query_params["tok"] = get_tok(uid, np.strip())
                st.success("✅ Password update ho gaya!")
            else:
                st.error("Purana password galat hai ya naya password 4 akshar se chhota hai.")

# --- TAB 4: APPROVALS ---
if role in ["Manager", "Admin"]:
    with tabs[3]:
        a1, a2 = st.tabs(["⏱️ Regularization", "🌴 Leaves"])
        with a1:
            for i, r in enumerate(db["Regularization"], 2):
                if r["Status"] == "Pending" and (role == "Admin" or str(r["Manager_ID"]).upper() == uid):
                    with st.container(border=True):
                        st.write(f"**{r['Name']}** ({r['Emp_ID']}) | Date: **{r['Target_Date']}** ({r['In_Time']} - {r['Out_Time']}) | _{r['Reason']}_")
                        rem = st.text_input("Remark", key=f"rr_{i}")
                        b1, b2 = st.columns(2)
                        if b1.button("✅ Approve", key=f"ra_{i}", use_container_width=True):
                            upd_row("Regularization", i, {"Status": "Approved", "Manager_Remark": rem})
                            ar_idx = next((idx for idx, a in enumerate(db["Attendance"], 2) if a["Date"] == r["Target_Date"] and str(a["Emp_ID"]).upper() == str(r["Emp_ID"]).upper()), None)
                            if ar_idx: upd_row("Attendance", ar_idx, {"In_Time": r["In_Time"], "Out_Time": r["Out_Time"], "Status": "Present (Regularized)"})
                            else: add_row("Attendance", {"Date": r["Target_Date"], "Emp_ID": r["Emp_ID"], "Name": r["Name"], "In_Time": r["In_Time"], "Out_Time": r["Out_Time"], "Work_Hours": "8.0", "In_Site": "Regularized", "Status": "Present (Regularized)", "Work_Note": r["Reason"]})
                            st.rerun()
                        if b2.button("❌ Reject", key=f"rj_{i}", use_container_width=True):
                            upd_row("Regularization", i, {"Status": "Rejected", "Manager_Remark": rem})
                            st.rerun()
        with a2:
            for i, l in enumerate(db["Leaves"], 2):
                if l["Status"] == "Pending" and (role == "Admin" or str(l["Manager_ID"]).upper() == uid):
                    with st.container(border=True):
                        st.write(f"**{l['Name']}** ({l['Emp_ID']}) | **{l['Leave_Type']}** ({l['From_Date']} to {l['To_Date']}) | _{l['Reason']}_")
                        rem = st.text_input("Remark", key=f"lr_{i}")
                        b1, b2 = st.columns(2)
                        if b1.button("✅ Approve", key=f"la_{i}", use_container_width=True):
                            upd_row("Leaves", i, {"Status": "Approved", "Manager_Remark": rem})
                            st.rerun()
                        if b2.button("❌ Reject", key=f"lj_{i}", use_container_width=True):
                            upd_row("Leaves", i, {"Status": "Rejected", "Manager_Remark": rem})
                            st.rerun()

# --- TAB 5: ADMIN PANEL ---
if role == "Admin":
    with tabs[-1]:
        ad1, ad2, ad3, ad4 = st.tabs(["🎛️ Controls", "📍 Sites/Holidays", "👥 Staff", "📊 Reports"])
        with ad1:
            with st.form("cfg_f"):
                ci = st.toggle("Punch-In Camera ON?", cfg.get("Punch_In_Camera") == "ON")
                co = st.toggle("Punch-Out Camera ON?", cfg.get("Punch_Out_Camera") == "ON")
                gr = st.toggle("GPS Required ON?", cfg.get("GPS_Required") == "ON")
                gf = st.toggle("Geo-Fencing Radius Lock ON?", cfg.get("Geo_Fencing") == "ON")
                c1, c2, c3 = st.columns(3)
                gm = c1.number_input("Grace (Min)", 0, 120, int(float(cfg.get("Grace_Minutes", 15))))
                hh = c2.number_input("Half-Day Hrs", 1.0, 10.0, float(cfg.get("Half_Day_Hours", 4.0)), 0.5)
                wo = c3.selectbox("Weekly Off", ["Sunday", "Saturday", "None"], index=0)
                dfid = st.text_input("Drive Folder ID (Optional)", cfg.get("Drive_Folder_ID", ""))
                if st.form_submit_button("Settings Save Karein", use_container_width=True, type="primary"):
                    new_c = {"Punch_In_Camera": "ON" if ci else "OFF", "Punch_Out_Camera": "ON" if co else "OFF", "GPS_Required": "ON" if gr else "OFF", "Geo_Fencing": "ON" if gf else "OFF", "Grace_Minutes": str(gm), "Half_Day_Hours": str(hh), "Weekly_Off": wo, "Drive_Folder_ID": dfid.strip()}
                    for i, r in enumerate(db["Settings"], 2):
                        if r["Setting_Key"] in new_c: upd_row("Settings", i, {"Setting_Value": new_c[r["Setting_Key"]]})
                    st.success("✅ Settings Saved!")
                    st.rerun()

        with ad2:
            with st.form("site_f"):
                sid, sname = st.text_input("Site ID (e.g. SITE02)").upper(), st.text_input("Site Name")
                c1, c2, c3 = st.columns(3)
                slat, slon, srad = c1.text_input("Latitude"), c2.text_input("Longitude"), c3.number_input("Radius (m)", 20, 5000, 200)
                if st.form_submit_button("Site Add Karein", use_container_width=True) and sid and sname and slat and slon:
                    add_row("Sites", {"Site_ID": sid, "Site_Name": sname, "Latitude": slat, "Longitude": slon, "Radius_Meters": str(srad), "Active": "Yes"})
                    st.rerun()
            if db["Sites"]: st.dataframe(pd.DataFrame(db["Sites"]), use_container_width=True, hide_index=True)
            with st.form("hol_f"):
                hd, hn = st.date_input("Holiday Date"), st.text_input("Occasion")
                if st.form_submit_button("Holiday Add Karein", use_container_width=True) and hn:
                    add_row("Holidays", {"Date": str(hd), "Occasion": hn})
                    st.rerun()

        with ad3:
            with st.form("add_u"):
                nid, nname, npwd = st.text_input("New Emp ID").upper(), st.text_input("Name"), st.text_input("Password")
                c1, c2, c3 = st.columns(3)
                nrole, nmgr, nsh = c1.selectbox("Role", ["Employee", "Manager", "Admin"]), c2.text_input("Manager ID", "ADMIN01").upper(), c3.text_input("Shift", "09:30")
                if st.form_submit_button("Staff Add Karein", use_container_width=True) and nid and nname and npwd:
                    add_row("Users", {"Emp_ID": nid, "Name": nname, "Password": npwd, "Role": nrole, "Manager_ID": nmgr, "Shift_Start": nsh, "Active": "Yes"})
                    st.rerun()
            sel_u = st.selectbox("Edit / Deactivate Staff:", [f"{u['Emp_ID']} - {u['Name']}" for u in db["Users"]])
            if sel_u:
                t_id = sel_u.split(" - ")[0]
                u_idx, u_obj = next((i, u) for i, u in enumerate(db["Users"], 2) if u["Emp_ID"] == t_id)
                with st.form("ed_u"):
                    en, ep = st.text_input("Name", u_obj["Name"]), st.text_input("Password", str(u_obj["Password"]))
                    c1, c2, c3 = st.columns(3)
                    er = c1.selectbox("Role", ["Employee", "Manager", "Admin"], index=["Employee", "Manager", "Admin"].index(u_obj["Role"]))
                    em = c2.text_input("Manager", u_obj["Manager_ID"]).upper()
                    ea = c3.selectbox("Active", ["Yes", "No"], index=0 if u_obj.get("Active", "Yes") == "Yes" else 1)
                    if st.form_submit_button("Update Staff", use_container_width=True):
                        upd_row("Users", u_idx, {"Name": en, "Password": ep, "Role": er, "Manager_ID": em, "Active": ea})
                        st.rerun()

        with ad4:
            c1, c2 = st.columns(2)
            yr = c1.selectbox("Year", [now_ist().year - 1, now_ist().year, now_ist().year + 1], index=1)
            mo = c2.selectbox("Month", list(range(1, 13)), index=now_ist().month - 1, format_func=lambda m: calendar.month_name[m])
            df_sum = build_summary(yr, mo, db, cfg)
            st.dataframe(df_sum, use_container_width=True, hide_index=True)

            ebuf = io.BytesIO()
            df_logs = pd.DataFrame(db["Attendance"])
            if not df_logs.empty:
                df_logs = df_logs[df_logs["Date"].astype(str).str.startswith(f"{yr}-{mo:02d}")].drop(columns=[c for c in ["In_Photo", "Out_Photo"] if c in df_logs.columns])
            with pd.ExcelWriter(ebuf, engine="openpyxl") as w:
                df_sum.to_excel(w, sheet_name="Monthly_Summary", index=False)
                df_logs.to_excel(w, sheet_name="Daily_Logs", index=False)
            st.download_button("📥 Excel Report Download (.xlsx)", ebuf.getvalue(), f"Attendance_{calendar.month_name[mo]}_{yr}.xlsx", use_container_width=True, type="primary")

            if db["Attendance"]:
                pick = st.selectbox("Selfie / Location Check:", [f"{r['Date']} | {r['Emp_ID']} - {r['Name']}" for r in reversed(db["Attendance"])])
                pd_dt, pd_emp = pick.split(" | ")[0], pick.split(" | ")[1].split(" - ")[0]
                rec_v = next(r for r in db["Attendance"] if r["Date"] == pd_dt and r["Emp_ID"] == pd_emp)
                st.caption(f"In: {rec_v.get('In_Time','-')} ({rec_v.get('In_Site','-')}) | Out: {rec_v.get('Out_Time','-')} ({rec_v.get('Out_Site','-')}) | Note: {rec_v.get('Work_Note','-')}")
                p1, p2 = st.columns(2)
                with p1:
                    show_photo(rec_v.get("In_Photo"), "In Selfie")
                    if str(rec_v.get("In_Location", "")).startswith("http"): st.markdown(f"[📍 In Map]({rec_v['In_Location']})")
                with p2:
                    show_photo(rec_v.get("Out_Photo"), "Out Selfie")
                    if str(rec_v.get("Out_Location", "")).startswith("http"): st.markdown(f"[📍 Out Map]({rec_v['Out_Location']})")
