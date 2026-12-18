"use client";
import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { api } from "../../../lib/api";
export default function PublicForm() {
  const { slug } = useParams();
  const [form, setForm] = useState(null), [answers, setAnswers] = useState({}), [done, setDone] = useState("");
  useEffect(() => { api(`/api/public/forms/${slug}`).then(setForm).catch(e => setDone(e.message)); }, [slug]);
  if (done) return <div style={{background:"#fff",padding:32,borderRadius:14,textAlign:"center"}}><h2>{done}</h2></div>;
  if (!form) return <p>Loading…</p>;
  async function submit() { try { const d = await api(`/api/public/forms/${slug}/submit`, { method: "POST",
    body: JSON.stringify({ student_name: document.getElementById("n").value, class_name: document.getElementById("c").value,
      department: document.getElementById("d").value, answers }) }); setDone(d.confirmation); }
    catch (e) { alert(e.message); } }
  return (<div><div style={{background:"#fff",padding:22,borderRadius:14}}><h1>{form.title}</h1><p>{form.description}</p>
    <input id="n" placeholder="Full name" style={{width:"100%",padding:10,margin:"5px 0"}} />
    <input id="c" placeholder="Class" style={{width:"100%",padding:10,margin:"5px 0"}} />
    <input id="d" placeholder="Department" style={{width:"100%",padding:10,margin:"5px 0"}} /></div>
    {form.sections.flatMap(s => s.questions).map(q => (
      <div key={q.id} style={{background:"#fff",padding:18,borderRadius:14,margin:"12px 0"}}>
        <b>{q.title}{q.required ? " *" : ""}</b>
        {(q.options || []).length ? q.options.map(o => (
          <label key={o} style={{display:"block",margin:"7px 0"}}>
            <input type="radio" name={q.id} onChange={() => setAnswers({ ...answers, [q.id]: o })} /> {o}</label>))
        : <input style={{width:"100%",padding:10,marginTop:8}} onChange={e => setAnswers({ ...answers, [q.id]: e.target.value })} />}
      </div>))}
    <button onClick={submit} style={{background:"#0f766e",color:"#fff",border:0,padding:"13px 34px",borderRadius:9}}>Submit</button></div>);
}
