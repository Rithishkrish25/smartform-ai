export const metadata = { title: "SmartForm AI" };
export default function RootLayout({ children }) {
  return (<html lang="en"><body style={{fontFamily:"system-ui",margin:0,background:"#f4f7f9"}}>
    <header style={{background:"#fff",borderBottom:"1px solid #dbe4ea",padding:"12px 22px",fontWeight:800,color:"#0b2a4a"}}>
      Smart<span style={{color:"#0f766e"}}>Form</span> AI</header>
    <main style={{maxWidth:1000,margin:"0 auto",padding:24}}>{children}</main></body></html>);
}
