
import { Bar } from 'react-chartjs-2';
import { Chart as ChartJS, CategoryScale, LinearScale, BarElement, Tooltip } from 'chart.js';
import { useState, useEffect } from "react";
import "../style/Dashboard.css";
import { API_URL } from "../api.js";
import Predict from "./Predict";
import Anomalies from "./Anomalies";

ChartJS.register(CategoryScale, LinearScale, BarElement, Tooltip);
const month=new Date().toLocaleString('default',{month:'long'})
async function getAuthenticatedArray(url) {
    const token = localStorage.getItem("token");
    if (!token) {
        window.location.href = "/login";
        throw new Error("Please log in to continue.");
    }
    const response = await fetch(url, { headers: { "Authorization": `Bearer ${token}` } });
    if (response.status === 401 || response.status === 422) {
        localStorage.removeItem("token");
        window.location.href = "/login";
        throw new Error("Your session expired. Please log in again.");
    }
    const data = await response.json().catch(() => null);
    if (!response.ok || !Array.isArray(data)) {
        throw new Error("Could not load dashboard data.");
    }
    return data;
}

function SummaryCard() {
    const [sumData, setsumData] = useState([]);
    const [error, setError] = useState("");
    useEffect(() => {
        async function getData() {
            try {
                setsumData(await getAuthenticatedArray(`${API_URL}/summary`));
            } catch {
                setError("Monthly spending insights could not be loaded.");
            }
        }
        getData();
    }, []);

    let sumExpenses = 0;
    for (let i = 0; i < sumData.length; i++) {
        sumExpenses += sumData[i].total;
    }
    let averageDailyExpenditure = sumData.length ? sumExpenses / sumData.length : 0;
    let highestSingleDayExpenditure = 0;
    for (let i = 0; i < sumData.length; i++) {
        if (sumData[i].total > highestSingleDayExpenditure) {
            highestSingleDayExpenditure = sumData[i].total;
        }
    }
    return (
        <div className="summaryCard">
            <h3>Monthly Spending Insights ({month}) 📊</h3>
            {error ? <p role="alert">{error}</p> : <div className="grid">
                <div className="box">
                    <p>Total Spent: Rs {sumExpenses.toFixed(2)}</p>
                </div>
                <div className="box">
                    <p>Average Daily Expenditure: Rs {averageDailyExpenditure.toFixed(2)}</p>
                </div>
                <div className="box">
                    <p>Highest Single Day Expenditure: Rs {highestSingleDayExpenditure.toFixed(2)}</p>
                </div>
            </div>}
        </div>
    )
}

function RecentTransactions() {
    const [transactions, settransactions] = useState([]);
    const [error, setError] = useState("");
    useEffect(() => {
        async function getData() {
            try {
                settransactions(await getAuthenticatedArray(`${API_URL}/gettransactions`));
            } catch {
                setError("Recent transactions could not be loaded.");
            }
        }
        getData();
    }, [])
    
    return (
        <div className="recentTransactions">
            <h3>Recent Transactions</h3>
            {error && <p role="alert">{error}</p>}
            <div className="t">
                <table className='tabl'>
                    <thead>
                        <tr>
                            <th>Date & Time</th>
                            <th>Category</th>
                            <th>Amount</th>
                        </tr>
                    </thead>
                    <tbody>
                        {transactions.map((t) => (
                            <tr key={t.transaction_id}>
                                <td>{t.time_details}</td>
                                <td>{t.category_name}</td>
                                <td style={{ fontWeight: "600", color: "#ffffff" }}>{t.amount}</td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
        </div>
    )
}

function TopCategories() {
    const [catData, setcatData] = useState([]);
    const [error, setError] = useState("");
    useEffect(() => {
        async function getData() {
            try {
                setcatData(await getAuthenticatedArray(`${API_URL}/categorywiseSpending`));
            } catch {
                setError("Category spending could not be loaded.");
            }
        }
        getData();
    }, []);

    let catList = [];
    for (let i = 0; i < catData.length; i++) {
        catList.push({
            category_id: catData[i].category_id,
            category_name: catData[i].category_name,
            spent_money: catData[i].spent_money
        })
    }
    catList.sort((a, b) => b.spent_money - a.spent_money);
    catList = catList.slice(0, 5);

    return (
        <div className="topCategories">
            <h3>Top Spending Categories</h3>
            {error && <p role="alert">{error}</p>}
            <div style={{ height: "250px", width: "100%", marginTop: "10px" }}>
                <Bar
                    data={{
                        labels: catList.map((c) => c.category_name),
                        datasets: [{
                            data: catList.map((c) => c.spent_money),
                            backgroundColor: '#2f83d7', borderRadius: 4
                        }]
                    }}
                    options={{
                        indexAxis: 'y',
                        maintainAspectRatio: false, plugins: { legend: { display: false } }
                    }}
                />
            </div>
        </div>
    )
}

function Dashboard() {
    return (
        <div className="dashboard">
            <div className="predict-wrapper" style={{ width: "100%", marginBottom: "20px" }}>
                <Predict />
            </div>
            <Anomalies />
            
            <SummaryCard />
            <div className="bottomSection">
                <TopCategories />
                <RecentTransactions />
            </div>
        </div>
    )
}

export default Dashboard;
