"use client";
import { useEffect, useState } from "react";
import { api } from "../lib/api";
export default function Home() {
  const [user, setUser] = useState(null), [forms, setForms] = useState([]), [err, setErr] = useState("");
  const [email, setEmail] = useState("faculty@smartform.local"), [pw, setPw] = useState("");
  async function load() { try { setUser(await api("/api/me")); setForms(await api("/api/forms")); } catch {} }
  useEffect(() => { load(); }, []);
  async function login() { try { const d = await api("/api/auth/login", { method: "POST",
    body: JSON.stringify({ email, password: pw }) });
    localStorage.setItem("sf_token", d.token); load(); } catch (e) { setErr(e.message); } }
  async function create() { const f = await api("/api/forms", { method: "POST", body: JSON.stringify({
    title: "Untitled form", theme: { color: "#0f766e" }, settings: { accepting: true, collect_name: true },
    audience: { type: "anyone" }, sections: [{ title: "Section 1", questions: [
      { qtype: "multiple_choice", title: "Question", options: ["Option 1", "Option 2"], correct: [], marks: 1 }] }] }) });
    setForms([f, ...forms]); }
  if (!user) return (<div style={{maxWidth:420,margin:"40px auto",background:"#fff",padding:24,borderRadius:14}}>
    <h2>Login</h2>{err && <p style={{color:"red"}}>{err}</p>}
    <input style={{width:"100%",padding:10,margin:"6px 0"}} value={email} onChange={e=>setEmail(e.target.value)} />
    <input style={{width:"100%",padding:10,margin:"6px 0"}} type="password" value={pw} onChange={e=>setPw(e.target.value)} />
    <button onClick={login} style={{background:"#0f766e",color:"#fff",border:0,padding:"10px 18px",borderRadius:8}}>Login</button></div>);
  return (<div><div style={{display:"flex",justifyContent:"space-between"}}><h2>My forms</h2>
    <button onClick={create} style={{background:"#0f766e",color:"#fff",border:0,padding:"9px 16px",borderRadius:8}}>+ Create form</button></div>
    {forms.map(f => (<div key={f.id} style={{background:"#fff",padding:16,borderRadius:12,margin:"10px 0"}}>
      <b>{f.title}</b> <span style={{color:"#64748b"}}>{f.status} · {f.response_count} responses</span>
      <div><a href={`/forms/${f.slug}`}>Public link</a></div></div>))}</div>);
}
