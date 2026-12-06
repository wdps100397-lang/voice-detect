import csv
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import statistics
import sys
from threading import Lock, Thread
from urllib.parse import parse_qs, urlsplit
import time

sys.path.insert(0, str(Path.cwd()))
from src.common import ROOT, read_json, save_json
from src.live import run_live_config
import sounddevice as sd
from src.audio_transport import endpoint_id

ANGLES = [(0,"正前"),(45,"左前"),(90,"正左"),(135,"左後"),(180,"正後"),
          (225,"右後"),(270,"正右"),(315,"右前")]
REPEATS=5
COUNTDOWN=2.0
SPEAK=3.5
WATCH=30.0
lock=Lock()
rows=[]
session={"phase":"idle","pending":None,"last_ui":0.,"folder":None,"close_after_trial":False,"message":""}
SLOTS=[(angle,n) for angle,_ in ANGLES for n in range(1,REPEATS+1)]
NAMES=dict(ANGLES)
TRIAL_FIELDS=["expected_deg","direction","trial","estimated_deg","error_deg","valid_windows","angle_windows_deg","fitted_estimated_deg","fitted_error_deg","level_windows","ended_at"]
def key(row):
    return row["expected_deg"],row["trial"]
def sort_trials():
    rows.sort(key=lambda row:SLOTS.index(key(row)))
def next_slot():
    existing={key(row) for row in rows}
    return next((slot for slot in SLOTS if slot not in existing),None)
def wrap(x):
    return (x+180)%360-180
def avg(angles):
    x=statistics.mean(math.cos(math.radians(a)) for a in angles)
    y=statistics.mean(math.sin(math.radians(a)) for a in angles)
    return math.degrees(math.atan2(y,x)) if math.hypot(x,y)>=.25 else None
def load_fit(setup):
    path=(setup or {}).get("fit_profile")
    return read_json(ROOT/Path(path)) if path else None

def fitted_estimate(angle):
    model=session.get("fit")
    if angle is None or not model:
        return None
    station=min(model["stations"],key=lambda row:abs(wrap(angle-row["raw_center_deg"])))
    return wrap(angle+station["offset_deg"])

def summary():
    result=[]
    for angle,name in ANGLES:
        trials=[r for r in rows if r["expected_deg"]==angle]
        measured=[r["estimated_deg"] for r in trials if r["estimated_deg"] is not None]
        errors=[r["error_deg"] for r in trials if r["error_deg"] is not None]
        fitted=[r["fitted_error_deg"] for r in trials if r.get("fitted_error_deg") is not None]
        fit_center=avg(fitted) if fitted else None
        fit_deviations=[wrap(e-fit_center) for e in fitted] if fit_center is not None else []
        center=avg(errors) if errors else None
        deviations=[wrap(e-center) for e in errors] if center is not None else []
        result.append(dict(expected_deg=angle,name=name,attempts=len(trials),valid=len(errors),
                           mean_estimate_deg=round(avg(measured),2) if measured and avg(measured) is not None else None,
                           mean_absolute_error_deg=round(statistics.mean(map(abs,errors)),2) if errors else None,
                           signed_bias_deg=round(center,2) if center is not None else None,
                           std_error_deg=round(statistics.stdev(deviations),2) if len(deviations)>1 else None,
                           fitted_mean_absolute_error_deg=round(statistics.mean(map(abs,fitted)),2) if fitted else None,
                           fitted_std_error_deg=round(statistics.stdev(fit_deviations),2) if len(fit_deviations)>1 else None))
    return result
def save():
    folder=session["folder"]
    save_json(folder/"trials.json",dict(reference="front 0, increasing toward left",trials=rows,summary=summary(),setup=session.get("setup")))
    for title, records in (("trials.csv",rows),("summary.csv",summary())):
        path=folder/title
        temporary=path.with_suffix(".tmp")
        with temporary.open("w",encoding="utf-8-sig",newline="") as file:
            writer=csv.DictWriter(file,fieldnames=TRIAL_FIELDS if title=="trials.csv" else list(records[0]))
            writer.writeheader()
            writer.writerows(records)
        temporary.replace(path)
def round_folders():
    return sorted(path for path in (ROOT/"runs").glob("*_eight_directions") if path.is_dir())

def new_round(setup=None):
    folder=ROOT/"runs"/(datetime.now().strftime("%Y%m%d_%H%M%S_%f")+"_eight_directions")
    folder.mkdir(parents=True)
    rows.clear()
    session.update(folder=folder,phase="idle",pending=None,close_after_trial=False,message="",error="",setup=setup,fit=load_fit(setup))
    save()
    print("RESULTS",folder,flush=True)

def finish(now):
    trial=session["pending"]
    if not trial or now<trial["end"]:
        return
    angles=trial["angle_windows_deg"]
    estimate=avg(angles) if len(angles)>=2 else None
    nominal=trial["expected_deg"]
    wrap_error=wrap(estimate-nominal) if estimate is not None else None
    fitted=fitted_estimate(estimate)
    result=dict(expected_deg=nominal,direction=trial["direction"],trial=trial["trial"],
                estimated_deg=round(estimate,3) if estimate is not None else None,
                error_deg=round(wrap_error,3) if wrap_error is not None else None,
                valid_windows=len(angles),angle_windows_deg=angles,
                fitted_estimated_deg=round(fitted,3) if fitted is not None else None,
                fitted_error_deg=round(wrap(fitted-nominal),3) if fitted is not None else None,
                level_windows=trial["level_windows"],
                ended_at=datetime.now().isoformat(timespec="seconds"))
    old=next((row for row in rows if key(row)==key(result)),None)
    if old is not None and estimate is None:
        session["message"]=f"{nominal}° 第 {trial['trial']} 次重錄沒有可靠角度，已保留原紀錄。"
    else:
        if old is not None:
            rows.remove(old)
        rows.append(result)
        sort_trials()
        save()
        value = "無可靠角度" if estimate is None else f"估計 {result['estimated_deg']}°，誤差 {result['error_deg']:+g}°"
        session["message"]=f"{nominal}° 第 {trial['trial']} 次：{value}"
        if fitted is not None:
            session["message"]+=f"｜擬合 {fitted:+.2f}°"
    session["pending"]=None
    session["close_after_trial"]=next_slot() is None
def on_event(event):
    if event["kind"]=="status" and event["phase"]=="ready":
        with lock:
            session["phase"]="ready"
    if event["kind"]!="features":
        return
    data=event["data"]["direction"]
    now=time.monotonic()
    with lock:
        trial=session["pending"]
        if trial and trial["begin"]+.6<=now<trial["end"]:
            trial["level_windows"].append({key:data[key] for key in
                ("status","azimuth_deg","level_dbfs","relative_db","fit_rms_db","usable_frames") if key in data})
            if data["status"]=="ok":
                trial["angle_windows_deg"].append(float(data["azimuth_deg"]))
        finish(now)
def should_stop():
    with lock:
        return session["phase"]=="stopping" or session["close_after_trial"] or time.monotonic()-session["last_ui"]>WATCH
def current_mode():
    return (session.get("setup") or {}).get("mode","speech_level")

def acquire():
    try:
        config=read_json(ROOT/"config/live.json")
        endpoint_suffixes = ["27f3048b-4287-4ece-9c9b-25bda1b003ae", "07789afd-1245-4b66-9c22-d74e825a69b2",
                             "d218fbca-c6a4-4c20-b0d7-683f2ae7a48d", "10292e93-dbfa-4644-8a1a-fddfbfed094e"]
        sd._terminate()
        sd._initialize()
        hosts = sd.query_hostapis()
        devices = {}
        for index, device in enumerate(sd.query_devices()):
            if device["max_input_channels"] and hosts[device["hostapi"]]["name"] == "Windows WASAPI":
                if "USBAudio2.0" in device["name"]:
                    suffix = endpoint_id(index).rsplit("{", 1)[-1].rstrip("}").lower()
                    devices[suffix] = index
        missing = [label for label, endpoint in zip("ABCD", endpoint_suffixes) if endpoint not in devices]
        if missing:
            raise RuntimeError("讀不到麥克風 " + "、".join(missing) + "，請確認是否插回原 USB 孔。")
        config.update(devices=[devices[key] for key in endpoint_suffixes], capture_mode="exclusive",
                      enable_speaker_recognition=False, enable_localization=True, localization_method=current_mode())
        geometry=read_json(ROOT/Path(config["array_config"]))
        model=session.get("fit")
        if model:
            expected=model["setup"]
            if geometry["positions_m"]!=expected["positions_m"] or geometry["level_reference_dbfs"]!=expected["center_reference_dbfs"]:
                raise ValueError("目前孔位或中心校正已變動，這一輪的擬合結果無法直接比較。")
        run_live_config(config,on_event,should_stop,geometry=geometry)
    except Exception as error:
        with lock:
            session.update(phase="error",error=str(error),pending=None)
    finally:
        with lock:
            if session["phase"]!="error":
                session.update(phase="done" if len(rows)==len(ANGLES)*REPEATS else "paused",pending=None)

PAGE="""<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>八方位聲源定位測試</title><style>
body{margin:0;background:#edf2ef;color:#172c26;font:16px/1.6 system-ui,sans-serif}main{max-width:850px;margin:auto;padding:30px 18px}section{background:white;padding:22px;margin:16px 0;border:1px solid #bfcfc7;border-radius:12px}button{background:#145c47;color:white;border:0;border-radius:7px;padding:10px 16px;font:inherit;margin:4px}button:disabled{opacity:.45}h1,h2,p{margin:0 0 10px}table{width:100%;border-collapse:collapse;text-align:right}th,td{border-bottom:1px solid #dce7e0;padding:5px}td:first-child,th:first-child{text-align:left}#cue{font-size:28px;font-weight:bold}
</style><main><h1>八方位聲源定位測試</h1><p id="round"></p><section>
<h2 id="target">0° · 正前</h2><p id="cue" aria-live="polite">等待開啟收音</p>
<p id="instructions">等畫面顯示「請說話」，用平常音量慢慢說「現在開始測試聲源定位」，說完保持安靜。</p>
<button id="start" disabled>開啟收音</button><button id="trial" disabled>開始這一次</button><button id="stop" disabled>停止收音</button><button id="new-round" disabled>另開新一輪</button>
<p id="detail"></p></section><section><h2>角度與誤差</h2>
<table><thead><tr><th>方向</th><th>已測／有效</th><th>平均原始角度</th><th>原始平均誤差</th><th>原始標準差</th><th>擬合平均誤差</th><th>擬合標準差</th></tr></thead><tbody id="summary"></tbody></table><p id="archives" hidden></p><p id="files" hidden><a href="/trials.csv">下載逐次紀錄</a> · <a href="/summary.csv">下載八方位摘要</a></p></section>
<section id="saved" hidden><h2>逐次紀錄</h2><p>選擇要重錄的那一筆。重錄有可用角度時，才更新原紀錄。</p>
<table><thead><tr><th>方向</th><th>次數</th><th>原始角度</th><th>原始誤差</th><th>擬合角度</th><th>操作</th></tr></thead><tbody id="saved-rows"></tbody></table></section></main>
<script>
const el=x=>document.getElementById(x);const pretty=x=>x==null?'—':x+'°';
let lastRows=null;
async function restartTrial(item,button) {
  button.disabled=true;
  const path='/retry?angle='+item.expected_deg+'&trial='+item.trial;
  const response=await fetch(path,{method:'POST'});
  if(!response.ok) {el('detail').textContent=(await response.json()).error; button.disabled=false;}
}
function drawSaved(s){
  const blocked=s.phase!=='ready'||s.pending;
  const fingerprint=JSON.stringify([s.rows,blocked]);
  if(lastRows===fingerprint)return;
  lastRows=fingerprint;
  el('saved').hidden=!s.rows.length;
  el('saved-rows').replaceChildren(...s.rows.map(item=>{
    const row=document.createElement('tr');
    for(const v of [item.expected_deg+'° '+item.direction,item.trial,pretty(item.estimated_deg),pretty(item.error_deg),pretty(item.fitted_estimated_deg)])
      row.insertCell().textContent=v;
    const button=document.createElement('button');
    button.textContent='重錄';button.disabled=blocked;
    button.setAttribute('aria-label',item.expected_deg+'度第'+item.trial+'次重錄');
    button.onclick=()=>restartTrial(item,button);
    row.insertCell().append(button);
    return row;
  }));
}
for(const action of ['start','trial','stop','new-round'])el(action).onclick=async()=>{el(action).disabled=true;const r=await fetch('/'+action,{method:'POST'});if(!r.ok)el('detail').textContent=(await r.json()).error;};
async function update(){try{const s=await fetch('/state').then(r=>r.json());el('target').textContent=s.target;
const broadband=s.mode==='level';
el('round').textContent="第 "+s.round+" 輪 · "+(broadband?"所有聲音":"人聲音量")+(s.fit?" · 八點擬合驗證":"");
el('instructions').textContent=broadband
  ? "把手機出聲孔放在指定方位，播放固定音量的沙沙音。倒數到記錄完成前，保持播放並固定手機。"
  : "等畫面顯示「請說話」，用平常音量慢慢說「現在開始測試聲源定位」，說完保持安靜。";
el('cue').textContent=s.cue;el('detail').textContent=s.detail;
el('new-round').disabled=!s.count||!['idle','paused','error','done'].includes(s.phase);
const archives=el('archives');
const identifiers=s.archives.map(x=>x.id).join(',');
if(archives.dataset.ids!==identifiers){
   archives.dataset.ids=identifiers;
   archives.hidden=!s.archives.length;
   archives.replaceChildren();
   s.archives.forEach(x=>{
     const a=document.createElement('a');
     a.href='/archive/'+x.id+'/summary.csv';
     a.textContent='第 '+x.round+' 輪摘要';
     archives.append(a,document.createTextNode('　'));
   });
}el('start').disabled=!['idle','paused','error','done'].includes(s.phase);
el('trial').disabled=s.phase!=='ready'||s.pending||!s.next;el('stop').disabled=!['opening','ready'].includes(s.phase);
el('files').hidden=!s.count;drawSaved(s);el('summary').replaceChildren(...s.summary.map(item=>{const row=document.createElement('tr');
for(const value of [item.expected_deg+'° '+item.name,item.attempts+'／'+item.valid,pretty(item.mean_estimate_deg),pretty(item.mean_absolute_error_deg),pretty(item.std_error_deg),pretty(item.fitted_mean_absolute_error_deg),pretty(item.fitted_std_error_deg)])row.insertCell().textContent=value;return row;}));
}catch(e){el('cue').textContent='無法連線到測試程式';}finally{setTimeout(update,220);}} update();
</script></html>"""

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_): pass
    def send(self,payload,status=200,mime="application/json; charset=utf-8"):
        data=payload if isinstance(payload,bytes) else json.dumps(payload,ensure_ascii=False).encode()
        self.send_response(status);self.send_header("Content-Type",mime);self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
    def do_GET(self):
        if self.path=="/":
            return self.send(PAGE.encode(),mime="text/html; charset=utf-8")
        with lock:
            if self.path.startswith("/archive/"):
                parts=self.path.split("/")
                if len(parts)==4 and parts[3] in ("summary.csv","trials.csv"):
                    folder=next((f for f in round_folders() if f.name==parts[2]),None)
                    if folder is not None and (folder/parts[3]).is_file():
                        return self.send((folder/parts[3]).read_bytes(),mime="text/csv; charset=utf-8")
                return self.send({"error":"找不到該輪結果"},404)
            if self.path=="/state":
                now=time.monotonic()
                session["last_ui"]=now
                finish(now)
                index=len(rows)
                trial=session["pending"]
                slot=key(trial) if trial else next_slot()
                phase=session["phase"]
                target="八方位已完成" if slot is None else f"{slot[0]}° · {NAMES[slot[0]]} · 第 {slot[1]}／{REPEATS} 次"
                if trial and trial.get("retry"):
                    target+="（重錄）"
                cues={"idle":"等待開啟收音","opening":"正在開啟四支麥克風","ready":"就位後按「開始這一次」",
                      "error":"收音無法啟動","done":"八方位測試完成","paused":"已暫停","stopping":"正在停止"}
                cue=cues.get(phase,"")
                if trial:
                    before="保持播放與位置" if current_mode()=="level" else "保持安靜"
                    during="量測中，保持播放" if current_mode()=="level" else "請說話"
                    cue=f"{before} · {math.ceil(trial['begin']-now)}" if now<trial["begin"] else f"{during} · {math.ceil(trial['end']-now)}"
                detail=session.get("error","") if phase=="error" else f"已完成 {index}／{len(SLOTS)} 次"
                if phase!="error" and session["message"]:
                    detail+="｜"+session["message"]
                folders=round_folders()
                current_round=folders.index(session["folder"])+1 if session["folder"] in folders else len(folders)+1
                archives=[dict(id=f.name,round=i+1) for i,f in enumerate(folders)
                          if f!=session["folder"] and (f/"summary.csv").is_file()]
                return self.send(dict(round=current_round,mode=current_mode(),fit=bool(session.get("fit")),archives=archives,count=index,phase=phase,pending=bool(trial),cue=cue,target=target,
                                      detail=detail,next=next_slot() is not None,summary=summary(),rows=rows))
            if self.path in ("/trials.csv","/summary.csv") and rows:
                name=self.path[1:]
                return self.send((session["folder"]/name).read_bytes(),mime="text/csv; charset=utf-8")
        return self.send({"error":"找不到頁面"},404)
    def do_POST(self):
        origin=self.headers.get("Origin")
        if origin and origin!=f"http://127.0.0.1:{self.server.server_port}":
            return self.send({"error":"請從本機測試頁操作"},403)
        with lock:
            now=time.monotonic()
            session["last_ui"]=now
            finish(now)
            phase=session["phase"]
            request=urlsplit(self.path)
            if request.path=="/start" and phase in ("idle","paused","error","done"):
                if session["folder"] is None:
                    folder=ROOT/"runs"/(datetime.now().strftime("%Y%m%d_%H%M%S_%f")+"_eight_directions")
                    folder.mkdir(parents=True)
                    session["folder"]=folder
                    print("RESULTS",folder,flush=True)
                session.update(phase="opening",close_after_trial=False)
                Thread(target=acquire,daemon=True).start()
            elif request.path=="/new-round" and phase in ("idle","paused","error","done") and rows:
                new_round(session.get("setup"))
            elif request.path in ("/trial","/retry") and phase=="ready" and not session["pending"]:
                retry=request.path=="/retry"
                if retry:
                    params=parse_qs(request.query)
                    try:
                        slot=int(params["angle"][0]),int(params["trial"][0])
                    except (KeyError,ValueError):
                        return self.send({"error":"找不到指定的測試紀錄"},400)
                    if not any(key(row)==slot for row in rows):
                        return self.send({"error":"該筆尚無紀錄，請從正常測試開始"},409)
                else:
                    slot=next_slot()
                    if slot is None:
                        return self.send({"error":"全部測試已完成，可選一筆重錄"},409)
                angle,n=slot
                session["pending"]=dict(expected_deg=angle,direction=NAMES[angle],trial=n,retry=retry,
                                        begin=now+COUNTDOWN,end=now+COUNTDOWN+SPEAK,angle_windows_deg=[],level_windows=[])
            elif self.path=="/stop" and phase in ("opening","ready"):
                session.update(phase="stopping",pending=None)
            else:
                return self.send({"error":"目前無法執行這個操作"},409)
        return self.send({"ok":True})

folders=round_folders()
if "--new-round" in sys.argv:
    setup_file=os.environ.get("VOICE_EIGHT_SETUP")
    new_round(read_json(Path(setup_file)) if setup_file else None)
elif folders:
    folder=folders[-1]
    session["folder"] = folder
    if (folder/"trials.json").is_file():
        saved=read_json(folder/"trials.json")
        rows.extend(saved.get("trials", []))
        session["setup"]=saved.get("setup")
        session["fit"]=load_fit(session["setup"])
        sort_trials()
        session["phase"]="done" if next_slot() is None else "paused" if rows else "idle"
with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
    print(f"EIGHT_DIRECTIONS http://127.0.0.1:{server.server_port}/",flush=True)
    server.serve_forever()
