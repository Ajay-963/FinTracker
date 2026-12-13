import { useState } from "react";
import "../style/auth.css"
import {API_URL} from "../api.js";
import { Link } from "react-router-dom";
function Register(){
  const [email, setEmail] = useState('');
  const [username,setUsername]=useState('');
  const [password,setPassword]=useState('');
  const [message,setmessage]=useState('');
  const [loading, setloading] = useState(false);
  
  const handleRegister=async(e)=>{
    e.preventDefault();
    setloading(true);

    try{
      const response=await fetch(`${API_URL}/register`,{
        method:"POST",
        headers:{
          "content-type":"application/json"
        },
        body:JSON.stringify({email,username,password})
      });
      const data=await response.json().catch(() => null);
            if(!response.ok){
                setmessage(typeof data?.message === "string" ? data.message : "Register failed");
                return;
            }
            setmessage(typeof data?.message === "string" ? data.message : "Registration successful.");
            if(typeof data?.access_token === "string") localStorage.setItem('token',data.access_token)
        }catch{
            setmessage("Network error");
        } finally {
            setloading(false);
        }
  }
  return <div className="auth-container">
    <div className="auth-card">
        
        <form onSubmit={handleRegister}>
          <h2 style={{color:"white"}}>Register</h2>
          <input type="email" placeholder="Email" value={email} onChange={(e)=>setEmail(e.target.value)} required />
          <input type="text" placeholder="Username" value={username} onChange={(e)=>setUsername(e.target.value)} required />
          <input type="password" placeholder="Password" value={password} onChange={(e)=>setPassword(e.target.value)} required />
          <button type="submit" disabled={loading}>{loading ? "Signing up…" : "Sign up"}</button>
          
        </form>
    </div>
    
    {message && <p>{message}</p>}
    <p style={{ color: "white", textAlign: "center", marginTop: "15px" }}>
                    Already have an account? <Link to="/login" style={{ color: "#4da6ff" }}>Login here</Link>
                </p>
  </div>
}
export default Register;
