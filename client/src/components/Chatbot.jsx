import { useState, useEffect, useRef } from "react";
import "../style/Chatbot.css";
import { API_URL } from "../api.js";

function getRateLimitMessage(retryAfter) {
    const value = typeof retryAfter === "string" ? retryAfter.trim() : "";
    if (!value) {
        return "The request limit has been reached. Please wait a moment before trying again.";
    }

    let seconds;
    if (/^\d+$/.test(value)) {
        seconds = Number(value);
        if (!Number.isSafeInteger(seconds)) {
            return "The request limit has been reached. Please wait a moment before trying again.";
        }
    } else {
        const retryAt = Date.parse(value);
        if (!Number.isFinite(retryAt)) {
            return "The request limit has been reached. Please wait a moment before trying again.";
        }
        seconds = Math.max(0, Math.ceil((retryAt - Date.now()) / 1000));
    }

    if (seconds === 0) return "The request limit has been reached. You can try again now.";
    return `The request limit has been reached. Please try again in ${seconds} ${seconds === 1 ? "second" : "seconds"}.`;
}


function Chatbot({open,toggle}){
    const [message,setmessage]=useState([{sender:"bot",text:"Hi! I am FinBot. Ask me anything about your spending this month."}]);
    const [input,setinput]=useState("")
    const [load,setload]=useState(null);
    const ref=useRef(null);
    useEffect(()=>{
        ref.current?.scrollIntoView({behavior:"smooth"});
    },[message])
    const send=async(e)=>{
        e.preventDefault();
        if(!input.trim())return;
        const token = localStorage.getItem("token");
        if (!token) {
            setmessage((prev) => [...prev, { sender: "bot", text: "Please log in to ask FinBot a question." }]);
            window.location.href = "/login";
            return;
        }
    
    const text=input;
    setinput("");
    setmessage((prev)=>[...prev,{sender:"user",text:text}]);
    setload(true);
    try{
            const response = await fetch(`${API_URL}/chat`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "Authorization": `Bearer ${token}`
                },
                body: JSON.stringify({ message: text })
            });
            const data = await response.json().catch(() => null);
        if (response.status === 429) {
            setmessage((prev) => [...prev, {
                sender: "bot",
                text: getRateLimitMessage(response.headers.get("Retry-After")),
            }]);
            return;
        }
        if (!response.ok && (response.status === 401 || response.status === 422)) {
            localStorage.removeItem("token");
            window.location.href = "/login";
            return;
        }
        if(response.ok && typeof data?.reply === "string"){
            setmessage((prev) => [...prev, { sender: "bot", text: data.reply }]);
        } 
        else{
            const errorMessage = [data?.reply, data?.message].find(
                (value) => typeof value === "string" && value.trim()
            ) || "Could not connect.";
            setmessage((prev) => [...prev, { sender:"bot", text: "Error: " + errorMessage }]);
        }
    }
    catch{
        setmessage((prev) => [...prev, { sender: "bot", text: "Network error. Please try again." }]);
    }
    finally {
            setload(false);
    }
}
return(
    <div className={`chat-drawer ${open ? "open" : ""}`}>
            <div className="chat-header">
                <h3>🤖 FinBot AI</h3>
                <button className="close-btn" onClick={toggle}>&times;</button>
            </div>
            
            <div className="chat-body">
                {message.map((msg, index) => (
                    <div key={index} className={`message ${msg.sender}`}>
                        {msg.text}
                    </div>
                ))}
                
                {load && (
                    <div className="typing-indicator">FinBot is analyzing...</div>
                )}
                <div ref={ref} />
            </div>

            <form className="chat-footer" onSubmit={send}>
                <input 
                    type="text" 
                    className="chat-input"
                    placeholder="Ask about your finances..." 
                    value={input}
                    onChange={(e) => setinput(e.target.value)}
                    disabled={load}
                />
                <button type="submit" className="send-btn" disabled={load || !input.trim()}>
                    {load ? "..." : "➤"}
                </button>
            </form>
        </div>
)

}
export default Chatbot;
