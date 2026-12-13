import { useState, useEffect } from "react";
import { API_URL } from "../api.js";
import "../style/Anomalies.css"; 

function Anomalies() {
    const [anomalies, setAnomalies] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");

    useEffect(() => {
        async function fetchAnomalies() {
            const token = localStorage.getItem("token");
            if (!token) {
                window.location.href = "/login";
                setLoading(false);
                return;
            }
            try {
                const response = await fetch(`${API_URL}/predict/anomalies`, {
                    headers: { "Authorization": `Bearer ${token}` }
                });
                if (response.status === 401 || response.status === 422) {
                    localStorage.removeItem("token");
                    window.location.href = "/login";
                    return;
                }
                const data = await response.json().catch(() => null);

                if (response.ok && Array.isArray(data?.anomalies)) {
                    setAnomalies(data.anomalies);
                } else {
                    setError("Anomaly information could not be loaded.");
                }
            } catch {
                setError("Anomaly information could not be loaded.");
            } finally {
                setLoading(false);
            }
        }
        fetchAnomalies();
    }, []);

    if (loading) return null; 

    if (error) return <p role="alert">{error}</p>;
    if (anomalies.length === 0) return null;

    return (
        <div className="anomalies-card">
            <div className="anomalies-header">
                <span className="anomalies-icon">⚠️</span>
                <h3 className="anomalies-title">Anomaly Detection</h3>
            </div>
            <p className="anomalies-subtitle">Our ML models flagged these unusual expenses:</p>
            
            <div className="anomalies-list">
                {anomalies.map((a) => (
                    <div key={a.transaction_id} className="anomalies-item">
                        <div className="anomalies-item-left">
                            <strong className="anomalies-cat">{a.category_name}</strong>
                            <span className="anomalies-date">{a.date}</span>
                        </div>
                        <div className="anomalies-amount">
                            ₹{a.amount.toLocaleString()}
                        </div>
                    </div>
                ))}
            </div>
        </div>
    );
}

export default Anomalies;
