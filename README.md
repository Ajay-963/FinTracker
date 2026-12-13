# 📊 FinTracker — AI-Powered Personal Finance Dashboard

FinTracker is a secure, full-stack web application designed to help users **track, analyze, and predict their expenses**.  
It goes beyond traditional finance apps by integrating **Machine Learning models** and a **Large Language Model (LLM)** for personalized financial advice.

---
## Deployment Architecture

- Frontend: React + Vite in `client/`, deployed as a Vercel project.
- Backend: Flask + Python in `server/`, deployed as a separate Vercel project.
- Both Vercel projects connect to the same GitHub repository.
- Database: Neon PostgreSQL.

## 🚀 Key Highlights

- 📈 Predict future spending using ML (burn-rate forecasting)
- 🚨 Detect unusual expenses using anomaly detection
- 🤖 AI-powered financial assistant (FinBot)
- 🔐 Secure authentication with JWT
- 📊 Interactive dashboards and visualizations

---

## 🧠 Machine Learning Features

### 📈 Predictive Analytics (Burn Rate)
- Uses **Linear Regression** on daily spending data  
- Forecasts end-of-month expenses  
- Displays predicted trajectory on charts  

### 🚨 Anomaly Detection
- Uses **Isolation Forest**  
- Identifies unusual transactions (spikes/outliers)  
- Helps detect unexpected expenses  

### 🧹 Data Processing
- Outlier filtering using **IQR (Interquartile Range)**  
- Clean time-based dataset for better predictions  

---

## 🤖 FinBot — AI Financial Assistant

- Built using the **Google Gen AI SDK (`google-genai`) with `gemini-3.5-flash-lite`**
- Uses **RAG (Retrieval-Augmented Generation)**  
- Injects real-time SQL insights into prompts  

Provides:
- Spending insights  
- Budget suggestions  
- Smart recommendations  

---

## 🏗️ Tech Stack

### Frontend
- React.js  
- React Router DOM  
- Custom CSS (dark theme + animations)  

### Backend
- Python (Flask)  
- Flask-JWT-Extended  
- Flask-CORS  

### Database
- Neon PostgreSQL  
- psycopg2  

### Machine Learning
- pandas, numpy  
- scikit-learn  

### Deployment
- Two separate Vercel projects connected to the same GitHub repository  

---

## 🔐 Security Features

- JWT-based authentication  
- Password hashing (Werkzeug)  
- Protected routes  
- Input validation  
- Chronological lock (no future transactions)  

---

## ⚙️ Core Features

### 1. Secure Authentication
- User registration & login  
- Encrypted passwords  
- JWT-based sessions  

### 2. Smart Transaction Management
- Add expenses with category & timestamp  
- Real-time balance updates  
- Strict validation system  

### 3. Predictive Analytics
- Daily spending aggregation  
- Monthly forecast  
- Interactive charts  

### 4. Anomaly Detection
- Flags unusual spending automatically  

### 5. AI Assistant (FinBot)
- Context-aware financial advice  
- Uses real-time database insights  
- Fallback system for reliability  

---

## 📊 System Architecture

User → React → Flask API → Neon PostgreSQL  
                             ↓  
                     ML Models (Regression + Isolation Forest)  
                             ↓  
                     Gemini API (FinBot)  

---



## 🚀 Future Improvements

- ARIMA / LSTM models  
- Mobile app  
- Bank API integration  
- Budget planning features  

---

## 🛠️ Setup

### Local development

Start the frontend:

```bash
cd client
npm install
npm run dev
```

Start the backend in a separate terminal:

```bash
cd server
pip install -r requirements.txt
python app.py
```

For Vercel, set variables in the corresponding project environment settings. For local backend development, supply the required values through the shell or an ignored local environment file. Do not commit secret values.

#### Frontend project (`client/`)

| Variable | Requirement | Purpose |
| --- | --- | --- |
| `VITE_API_BASE_URL` | Required for production builds; optional locally, where the app defaults to `http://localhost:5000` | Flask API base URL. |

#### Backend project (`server/`)

| Variable | Requirement | Purpose |
| --- | --- | --- |
| `APP_ENV` | Set to `production` in Vercel; local development defaults to `development` | Selects the Flask environment. |
| `DATABASE_URL` | Required | Neon PostgreSQL connection URL. |
| `JWT_SECRET_KEY` | Required; use at least 32 bytes in production | Signs Flask JWTs. |
| `GEMINI_API_KEY` | Required in production | Connects FinBot to Gemini. |
| `FRONTEND_ORIGIN` | Required in production | Allowed frontend origin or comma-separated origins for CORS. |
| `DB_SSLMODE` | Optional; defaults to `require` | PostgreSQL SSL mode. |
| `FLASK_DEBUG` | Optional; defaults to `false` and is disabled in production | Enables local Flask debug mode. |

Each Vercel project uses the same repository with its own root directory: `client/` for the frontend and `server/` for the backend.

---

