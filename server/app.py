from flask import Flask, request, jsonify, g, has_request_context
from flask_cors import CORS
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import generate_password_hash, check_password_hash
from flask_jwt_extended import JWTManager, create_access_token, jwt_required, get_jwt_identity

import psycopg2
import psycopg2.extras
import os

from dotenv import load_dotenv

load_dotenv()

import pandas as pd
from sklearn.linear_model import LinearRegression
from sklearn.ensemble import IsolationForest
import datetime
import calendar
import math
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import re
from google import genai
from google.genai import types

app=Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 64 * 1024
app_env = os.getenv('APP_ENV', 'development').strip().lower()
if app_env not in {'development', 'production'}:
    raise RuntimeError('APP_ENV must be either development or production.')
is_production = app_env == 'production'

db_url = os.getenv('DATABASE_URL')
if not db_url:
    raise RuntimeError('DATABASE_URL is required to start the application.')

jwt_secret_key = os.getenv('JWT_SECRET_KEY')
if not jwt_secret_key:
    raise RuntimeError('JWT_SECRET_KEY is required to start the application.')
if is_production and len(jwt_secret_key.encode('utf-8')) < 32:
    raise RuntimeError('JWT_SECRET_KEY must be at least 32 bytes when APP_ENV=production.')

def _load_gemini_api_key():
    api_key = os.getenv('GEMINI_API_KEY')
    api_key = api_key.strip() if api_key else None
    if is_production and not api_key:
        raise RuntimeError('GEMINI_API_KEY is required when APP_ENV=production.')
    return api_key


gemini_api_key = _load_gemini_api_key()
GEMINI_REQUEST_TIMEOUT_MS = 8000
gemini_client = (
    genai.Client(
        api_key=gemini_api_key,
        http_options=types.HttpOptions(timeout=GEMINI_REQUEST_TIMEOUT_MS),
    )
    if gemini_api_key
    else None
)
GEMINI_CHAT_MODEL = 'gemini-3.5-flash-lite'
MAX_CHAT_MESSAGE_LENGTH = 4000
MAX_CHAT_RESPONSE_LENGTH = 4000
CHAT_RATE_LIMIT_REQUESTS = 10
CHAT_RATE_LIMIT_WINDOW_SECONDS = 60


class GeminiResponseUnavailable(Exception):
    """Raised when Gemini returns no usable text response."""


def log_gemini_failure(exc):
    exception_class = type(exc).__name__
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', exception_class):
        exception_class = 'UnknownException'

    provider_http_status = getattr(exc, 'code', None)
    if type(provider_http_status) is not int or not 100 <= provider_http_status <= 599:
        provider_http_status = None

    provider_error_code = getattr(exc, 'status', None)
    if not isinstance(provider_error_code, str) or not re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', provider_error_code):
        provider_error_code = None

    app.logger.error(
        'Gemini request failed endpoint=chat exception_class=%s provider_http_status=%s provider_error_code=%s',
        exception_class,
        provider_http_status if provider_http_status is not None else 'unavailable',
        provider_error_code or 'unavailable',
    )

frontend_origin_setting = os.getenv('FRONTEND_ORIGIN', '').strip()
if is_production and not frontend_origin_setting:
    raise RuntimeError('FRONTEND_ORIGIN is required when APP_ENV=production.')
if frontend_origin_setting:
    frontend_origins = [origin.strip().rstrip('/') for origin in frontend_origin_setting.split(',') if origin.strip()]
else:
    frontend_origins = ['http://localhost:5173', 'http://127.0.0.1:5173']
if is_production and '*' in frontend_origins:
    raise RuntimeError('FRONTEND_ORIGIN must not use a wildcard in production.')
CORS(
    app,
    origins=frontend_origins,
    supports_credentials=True,
    allow_headers=['Content-Type', 'Authorization'],
)

debug_value = os.getenv('FLASK_DEBUG', 'false').strip().lower()
debug_requested = debug_value in {'1', 'true', 'yes', 'on'}
debug_enabled = debug_requested and not is_production
app.config['DEBUG'] = debug_enabled
app.config['JWT_SECRET_KEY'] = jwt_secret_key
app.config['JWT_ACCESS_TOKEN_EXPIRES'] = timedelta(hours=24)
jwt=JWTManager(app)

# Open one short-lived connection per request to avoid a retained process-local
# pool in serverless instances. Use Neon's pooled connection URL in Vercel.
db_sslmode = os.getenv('DB_SSLMODE', 'require')

def db():
    try:
        conn = psycopg2.connect(db_url, sslmode=db_sslmode)
        if has_request_context():
            g.database_connection = conn
        return conn
    except Exception as exc:
        # Avoid exposing connection details through downstream API errors.
        raise RuntimeError('Could not connect to the configured database.') from exc


def close_db_resources(conn, cur=None):
    """Close a cursor when present and always close its connection."""
    try:
        if cur is not None and not cur.closed:
            cur.close()
    finally:
        if conn is not None and not conn.closed:
            conn.close()


def consume_chat_rate_limit(cur, user_id):
    """Atomically consume one per-user fixed-window allowance in PostgreSQL."""
    window = CHAT_RATE_LIMIT_WINDOW_SECONDS
    cur.execute(
        """
        WITH request_clock AS MATERIALIZED (
            SELECT clock_timestamp() AS now
        )
        INSERT INTO chat_rate_limits (user_id, window_started_at, request_count)
        SELECT %s, request_clock.now, 1
        FROM request_clock
        WHERE TRUE
        ON CONFLICT (user_id) DO UPDATE
        SET window_started_at = CASE
                WHEN chat_rate_limits.window_started_at <= (SELECT now FROM request_clock) - (%s * INTERVAL '1 second')
                THEN (SELECT now FROM request_clock)
                ELSE chat_rate_limits.window_started_at
            END,
            request_count = CASE
                WHEN chat_rate_limits.window_started_at <= (SELECT now FROM request_clock) - (%s * INTERVAL '1 second')
                THEN 1
                ELSE LEAST(chat_rate_limits.request_count + 1, %s)
            END
        RETURNING request_count,
                  window_started_at + (%s * INTERVAL '1 second')
        """,
        (user_id, window, window, CHAT_RATE_LIMIT_REQUESTS + 1, window),
    )
    row = cur.fetchone()
    if not row or type(row[0]) is not int or not isinstance(row[1], datetime.datetime):
        raise RuntimeError('Chat rate-limit state is unavailable.')
    return row


@app.teardown_request
def close_request_database_connection(_error=None):
    """Final safety net for cursor creation/query failures on any route."""
    conn = g.pop('database_connection', None)
    if conn is not None and not conn.closed:
        conn.close()


@app.errorhandler(Exception)
def handle_unexpected_error(error):
    """Keep uncaught internal details out of API responses."""
    from werkzeug.exceptions import HTTPException
    if isinstance(error, HTTPException):
        return error
    app.logger.error('Unhandled application error.')
    return jsonify({'message': 'Internal server error.'}), 500


@app.errorhandler(RequestEntityTooLarge)
def handle_oversized_request(_error):
    message = 'Request body is too large.'
    if request.path == '/chat':
        return jsonify({'reply': message}), 413
    return jsonify({'message': message}), 413


#_____________________________________________________________________________________________________________________________________#
#authentication section

#register
@app.route('/register', methods=['POST'])
def register():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'message': 'A valid JSON object is required.'}), 400

    email = data.get('email')
    username = data.get('username')
    password = data.get('password')
    if not all(isinstance(value, str) for value in (email, username, password)):
        return jsonify({'message': 'Email, username and password must be strings.'}), 400
    email = email.strip()
    username = username.strip()
    if not email or not username or not password.strip():
        return jsonify({'message': 'Fill the required fields'}), 400
    if len(email) > 100 or len(username) > 50 or len(password) > 1024:
        return jsonify({'message': 'One or more fields exceed the allowed length.'}), 400

    conn=None
    cur=None
    try:
        conn=db()
        cur=conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        cur.execute("select * from users where email=%s",(email,))
        if cur.fetchone():
            cur.close()
            return jsonify({'message':'User already exist'}),400
        hp=generate_password_hash(password)
        cur.execute("insert into users (name,email,passhash) values (%s, %s, %s)",(username,email,hp))
        conn.commit()
        cur.close()
        return jsonify({'message': 'User registered successfully!'}), 201
    except psycopg2.errors.UniqueViolation as exc:
        if conn:
            conn.rollback()
        constraint = getattr(getattr(exc, 'diag', None), 'constraint_name', None)
        if constraint == 'users_email_key':
            return jsonify({'message': 'User already exist'}), 400
        app.logger.error('Registration database operation failed.')
        return jsonify({'message':'Server error.Sorry for inconvenience caused!'}),500
    except Exception:
        if conn:
            conn.rollback()
        app.logger.error("Registration database operation failed.")
        return jsonify({'message':'Server error.Sorry for inconvenience caused!'}),500
    finally:
        close_db_resources(conn, cur)



#login
@app.route('/login', methods=['POST'])
def login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'message': 'A valid JSON object is required.'}), 400
    email = data.get('email')
    password = data.get('password')
    if not isinstance(email, str) or not isinstance(password, str):
        return jsonify({'message': 'Email and password must be strings.'}), 400
    email = email.strip()
    if not email or not password.strip():
        return jsonify({'message':'Fill the required fields'}),400
    if len(email) > 100 or len(password) > 1024:
        return jsonify({'message': 'Email or password exceeds the allowed length.'}), 400
    conn=None
    cur=None
    try:
        conn=db()
        cur=conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        cur.execute("select user_id, email, passhash from users where email=%s",(email,))
        user=cur.fetchone()
        cur.close()
        if user and check_password_hash(user['passhash'],password):
            access_token=create_access_token(identity=str(user['user_id']))
            return jsonify({'message':'Login successful.','access_token':access_token,'user_id':user['user_id']}),200
        return jsonify({'message':'Invalid credentials.'}),401
    except Exception as e:
        app.logger.error("Login database operation failed.")
        return jsonify({'message':'Server error.Sorry for inconvenience caused!'}),500
    finally:
        close_db_resources(conn, cur)
        

@app.route('/protected',methods=['GET'])
@jwt_required()
def protected():
    u=get_jwt_identity()
    return jsonify({'message':f'Welcome,{u}!'}), 200






#____________________________________________________________________________________________________________________#
#profile section
@app.route('/profile',methods=['GET'])
@jwt_required()
def profile():
    uid = get_jwt_identity()

    if not uid:
        return jsonify({'message': 'user_id is required.'}), 400
    conn=None
    cur=None
    try:
        conn=db()
        cur=conn.cursor()
        
        cur.execute("""
                        select name, email from users where users.user_id=%s
                    """,(uid,))
        
        pro=cur.fetchone()
        if pro:
            return jsonify({'username':pro[0],'email':pro[1]})
        else:
            return jsonify({'message':'User not found'})
    except Exception as e:
        app.logger.error('Profile database operation failed.')
        return jsonify({'message':'Server error. Please try again.'}),500
    finally:
        close_db_resources(conn, cur)

@app.route('/delete-account', methods=['DELETE'])
@jwt_required()
def delete_account():
    uid = get_jwt_identity()
    if not uid:
        return jsonify({'message': 'User ID is required.'}), 400
    conn = None
    cur = None
    try:
        conn = db()
        cur = conn.cursor()
        
        cur.execute("delete from transactions where user_id = %s", (uid,))
        cur.execute("delete from accounts where user_id = %s", (uid,))
        cur.execute("delete from users where user_id = %s", (uid,))
        conn.commit()
        
        return jsonify({'message': 'Account and all data deleted permanently.'}), 200
    except Exception as e:
        if conn:
            conn.rollback()
        app.logger.error("Account deletion database operation failed.")
        return jsonify({'message': 'Server error during deletion.'}), 500
    finally:
        close_db_resources(conn, cur)
#____________________________________________________________________________________________________________________#
#accounts section

'''
@app.route('/accounts',methods=['POST'])
@jwt_required()
def create_account():
    data=request.get_json()
    uid = get_jwt_identity()
    name=data.get('name')
    bal=data.get('balance',0.00)

    if not uid or not name:
        return jsonify({'message':'user id and name are requireed'}),400
    conn=None
    try:
        conn=db()
        cur=conn.cursor()
        cur.execute("insert into accounts (user_id,name,balance) values (%s,%s,%s) returning account_id",(uid,name,bal))
        acc_id=cur.fetchone()[0]
        conn.commit()
        return jsonify({'message':'Account created successfully','account_id':acc_id,'name':name,'balance':bal}),201
    except Exception as e:
        if conn:
            conn.rollback()
        return jsonify({'message':str(e)}),500
    finally:
        if conn:
            cur.close()
            conn.close()

@app.route('/accounts',methods=['GET'])
@jwt_required()
def get_account():
    uid = get_jwt_identity()
    if not uid:
        return jsonify({'message':'user_id is required.'}),400
    conn=None
    try:
        conn=db()
        cur=conn.cursor()
        cur.execute("select account_id,name,balance from accounts where user_id=%s",(uid,))
        acc=cur.fetchall()
        acc_list=[]
        for i in acc:
            acc_list.append({
                "account_id":i[0],"name":i[1],"balance":float(i[2])
            })
        return jsonify({'accounts':acc_list}),200
    except Exception as e:
        return jsonify({'message':str(e)}),500
    finally:
        if(conn):
            cur.close()
            conn.close()






'''
#___________________________________________________________________________________________#
# categories section

@app.route('/categories',methods=['GET'])
def get_cat():
    conn=None
    cur=None
    try:
        conn=db()
        cur=conn.cursor()
        cur.execute("select category_id, name from categories")
        cat=cur.fetchall()
        cat_list=[]
        for i in cat:
            cat_list.append({
                'category_id':i[0],
                'name':i[1],
            })
        return jsonify(cat_list),200
    except Exception as e:
        app.logger.error('Categories database operation failed.')
        return jsonify({'message':'Server error. Please try again.'}),500
    finally:
        close_db_resources(conn, cur)


@app.route('/categorywiseSpending',methods=['GET'])
@jwt_required()
def get_categorywise():
    uid = get_jwt_identity()

    if not uid:
        return jsonify({'message': 'user_id is required.'}), 400
    conn=None
    cur=None
    try:
        conn=db()
        cur=conn.cursor()
        
        cur.execute("""
                        select c.name,c.category_id,SUM(t.amount)
                    from transactions t,categories c
                    where t.category_id=c.category_id and t.user_id=%s
                    group by c.name,c.category_id
                    order by SUM(t.amount) desc
                    """,(uid,))
        
        sp=cur.fetchall()

        sp_list=[]
        for i in sp:
            sp_list.append({
                'category_name':i[0],
                'category_id':i[1],
                'spent_money':float(i[2])
            })
        return jsonify(sp_list),200
    except Exception as e:
        app.logger.error('Category spending database operation failed.')
        return jsonify({'message':'Server error. Please try again.'}),500
    finally:
        close_db_resources(conn, cur)


#________________________________________________________________________________________________________#
#transaction section

@app.route('/addtransactions',methods=['POST'])
@jwt_required()
def add_transaction():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'message': 'A valid JSON object is required.'}), 400

    uid = get_jwt_identity()
    cid = data.get('category_id')
    kharcha = data.get('amount')

    if not uid or cid is None or kharcha is None:
        return jsonify({'message': 'Missing required fields'}), 400

    if isinstance(cid, bool) or not isinstance(cid, (int, str)):
        return jsonify({'message': 'category_id must be a valid category.'}), 400
    try:
        category_id = int(cid)
    except (TypeError, ValueError):
        return jsonify({'message': 'category_id must be a valid category.'}), 400
    if category_id <= 0 or category_id > 2147483647 or (isinstance(cid, str) and not cid.strip().isdigit()):
        return jsonify({'message': 'category_id must be a valid category.'}), 400

    if isinstance(kharcha, bool):
        return jsonify({'message': 'amount must be a valid non-negative number.'}), 400
    try:
        amount = Decimal(str(kharcha))
    except (InvalidOperation, TypeError, ValueError):
        return jsonify({'message': 'amount must be a valid non-negative number.'}), 400
    if not amount.is_finite() or amount < 0 or amount > Decimal('9999999999999.99'):
        return jsonify({'message': 'amount must be a valid non-negative number.'}), 400
    try:
        if amount != amount.quantize(Decimal('0.01')):
            return jsonify({'message': 'amount may have no more than two decimal places.'}), 400
    except InvalidOperation:
        return jsonify({'message': 'amount must be a valid non-negative number.'}), 400

    time_details = data.get('time_details')
    if not time_details:
        time_details = datetime.datetime.now()
    elif not isinstance(time_details, str):
        return jsonify({'message': 'time_details must be a valid date and time.'}), 400
    else:
        try:
            datetime.datetime.fromisoformat(time_details)
        except ValueError:
            return jsonify({'message': 'time_details must be a valid date and time.'}), 400

    conn = None
    cur = None
    try:
        conn = db()
        cur = conn.cursor()

        cur.execute('SELECT 1 FROM categories WHERE category_id = %s', (category_id,))
        if cur.fetchone() is None:
            conn.rollback()
            return jsonify({'message': 'category_id must reference an existing category.'}), 400

        cur.execute(
            "insert into transactions (user_id, category_id, amount, time_details) values (%s, %s, %s, %s) returning transaction_id",
            (uid, category_id, amount, time_details)
        )
        tid = cur.fetchone()[0]

        # cur.execute("update accounts set balance=balance-%s where user_id=%s",(kharcha,uid))
        conn.commit()
        return jsonify({'message': 'Transaction added successfully!', 'transaction_id': tid}), 201

    except psycopg2.errors.ForeignKeyViolation as exc:
        if conn:
            conn.rollback()
        constraint = getattr(getattr(exc, 'diag', None), 'constraint_name', None)
        if constraint == 'transactions_category_id_fkey':
            return jsonify({'message': 'category_id must reference an existing category.'}), 400
        app.logger.error('Transaction insert failed due to a database constraint.')
        return jsonify({'message': 'Server error. Please try again.'}), 500
    except Exception:
        if conn:
            conn.rollback()
        app.logger.error('Transaction insert failed.')
        return jsonify({'message': 'Server error. Please try again.'}), 500
    finally:
        close_db_resources(conn, cur)

@app.route('/gettransactions',methods=['GET'])
@jwt_required()
def get_transactions():
    uid = int(get_jwt_identity())
    
    if not uid:
        return jsonify({'message': 'user_id is required.'}), 400
    conn = None
    cur = None
    try:
        conn = db()
        cur = conn.cursor()
        cur.execute("""
               select  t.transaction_id,t.amount,t.time_details,c.name
               from transactions t, categories c
               where t.category_id=c.category_id and t.user_id=%s
                order by t.time_details desc
                limit 5       
        """,(uid,))
        t=cur.fetchall()
        t_list=[]
        for i in t:
            t_list.append({
                'transaction_id':i[0],
                'amount':float(i[1]),
                'time_details':i[2].strftime("%Y-%m-%d %H:%M:%S"),
                'category_name':i[3]
            })
        return jsonify(t_list), 200
    except Exception:
        app.logger.error('Recent transaction query failed.')
        return jsonify({'message':'Server error. Please try again.'}),500
    finally:
        close_db_resources(conn, cur)




#total expences
#avg daily exp
#mode exp
@app.route('/summary',methods=['GET'])
@jwt_required()
def summary():
    uid = get_jwt_identity()

    if not uid:
        return jsonify({'message': 'user_id is required.'}), 400
    conn = None
    cur = None
    try:
        conn = db()
        cur = conn.cursor()
        cur.execute("""
                    select date(time_details) as spend_date, sum(amount) as total
                    from transactions
                    where user_id=%s 
                    and extract(month from time_details)=extract(month from current_date)
                    and extract(year from time_details)=extract(year from current_date)
                    group by date(time_details)
                    order by date(time_details) asc;
                    """,(uid,))
        
        t=cur.fetchall()
        t_list=[]
        for i in t:
            t_list.append({
                'spend_date':i[0].strftime("%Y-%m-%d"),
                'total':float(i[1]),
            })
        return jsonify(t_list), 200
    except Exception as e:
        app.logger.error('Monthly summary database operation failed.')
        return jsonify({'message':'Server error. Please try again.'}),500
    finally:
        close_db_resources(conn, cur)


#______________________________________________________________________________________________________________________________________#
# ML Section

@app.route('/predict/burn-rate',methods=['GET'])
@jwt_required()
def predict():
    uid=get_jwt_identity()
    if not uid:
        return jsonify({'message':'Please login to continue.'}),400
    today=datetime.date.today()
    current_month=today.month
    current_year=today.year
    conn=None
    cur=None
    try:
        conn=db()
        cur=conn.cursor()
        
        cur.execute("""
                select extract(day from time_details) as day, amount
                from transactions
                where user_id=%s
                  and extract(month from time_details)=%s
                  and extract(year from time_details)=%s
                order by day asc;
                    """,(uid,current_month,current_year))
        rows=cur.fetchall()
        
        day=today.day
        days=calendar.monthrange(today.year,today.month)[1]
        
        if not rows:
            return jsonify({
                "message": "Not enough data to predict yet.", 
                "predicted_total": 0,
                "current_spend": 0,
                "current_day": day,
                "days_in_month": days
            }), 200
            
        #the suffix f is used to represent filter eg. dailyf->daily filtered data
        df=pd.DataFrame(rows,columns=['day','amount'])
        df['amount'] = pd.to_numeric(df['amount'], downcast='float')

        daily = df.groupby('day')['amount'].sum().reset_index()
        daily['psum'] = daily['amount'].cumsum()
        
        totalamount = float(daily['psum'].iloc[-1])


        if len(df) >= 10:
            iso_model = IsolationForest(contamination=0.05, random_state=10)
            df['flag'] = iso_model.fit_predict(df[['amount']])
            dff = df[df['flag'] == 1]  #-1 means anomaly
        else:
            dff = df
        
        if dff['day'].nunique() < 2:
            dff = df

        dailyf = dff.groupby('day')['amount'].sum().reset_index()
        dailyf['psum_clean'] = dailyf['amount'].cumsum()
        
        xf = dailyf[['day']].values
        yf = dailyf['psum_clean'].values
        
        if len(xf) < 2:
            return jsonify({
                "message": "Not enough data to predict yet.", 
                "predicted_total": 0,
                "current_spend": totalamount,
                "current_day": day,
                "days_in_month": days
            }), 200


        model=LinearRegression()
        model.fit(xf, yf)
        
        daily_rate=model.coef_[0]   # daily rate is the rate of spending without considering anomalies
        rem=days-day
        predicted_total=totalamount+(daily_rate*rem) #imp


        chart_data = []
        for d, s in zip(daily['day'].values, daily['psum'].values):
            chart_data.append({
                "day": int(d), 
                "actual": float(s)
            })
            
        chart_data[-1]["forecast"] = totalamount
        chart_data.append({
            "day": days, 
            "forecast": float(predicted_total)
        })

        #AI insights#
        try:
            cur.execute("""
                select c.name, sum(t.amount) as cat_total
                from transactions t
                join categories c on t.category_id = c.category_id
                where t.user_id = %s 
                and extract(month from t.time_details) = %s
                and extract(year from t.time_details) = %s
                group by c.name
                order by cat_total desc
                limit 2;
            """, (uid, current_month, current_year))
            top_cats = cur.fetchall()
            
            cat_text = ""
            if top_cats:
                cat_text = " Their top 2 heaviest expenses are " + " and ".join([f"{r[0]} (₹{r[1]})" for r in top_cats]) + "."

            prompt = f"""
            You are a helpful and direct financial advisor. 
            The user has spent ₹{totalamount} in {day} days.{cat_text} Their projected spend is ₹{predicted_total:.2f} for the month.
            
            Provide clear, actionable, and encouraging financial advice. 
            Format your response strictly as 2 or 3 bullet points using the '•' symbol. Do NOT use markdown asterisks.
            
            Rules:
            - If the projection is high, suggest practical, simple ways to cut back on their specific top 2 categories.
            - If the spending is well-controlled, offer brief, friendly praise.
            - Keep the tone simple, professional, and easy to read.
            """
            
            # Uncomment below 2 lines when ready to use actual Gemini API(limited acces hi hai isiliye soch samajh ke use krna)
            # Gemini generation remains intentionally disabled for burn-rate insights.
            ai_insight = "Our AI Analyst is currently busy. Please check back later!"
            
        except Exception:
            app.logger.error("Burn-rate insight generation failed.")
            ai_insight = "Our AI Analyst is currently busy. Please check back later!"

        return jsonify({
                "message": "Prediction generated successfully.", 
                "predicted_total": float(predicted_total),
                "current_spend": float(totalamount),
                "current_day": day,
                "days_in_month": days,
                "chart_data": chart_data,
                "ai_insight": ai_insight
            }), 200
            
    except Exception:
        app.logger.error('Burn-rate prediction failed.')
        return jsonify({'message': 'Unable to generate prediction right now.'}), 500
    finally:
        close_db_resources(conn, cur)


@app.route('/predict/anomalies', methods=['GET'])
@jwt_required()
def get_anomalies():
    uid = get_jwt_identity()
    if not uid:
        return jsonify({'message': 'Please login to continue.'}), 400
    conn = None
    cur = None
    try:
        conn = db()
        cur = conn.cursor()
        cur.execute("""
            select t.transaction_id, t.amount, c.name, t.time_details, t.category_id
            from transactions t
            join categories c ON t.category_id = c.category_id
            where t.user_id = %s
            order by t.time_details desc;
        """, (uid,))
        rows = cur.fetchall()
        if len(rows) < 10:
            return jsonify({
                "message": "Not enough data. Need at least 10 transactions to detect anomalies.", 
                "anomalies": []
            }), 200
        df = pd.DataFrame(rows, columns=['id', 'amount', 'cat_name', 'date', 'cat_id'])
        df['amount'] = pd.to_numeric(df['amount'], downcast='float')
        model = IsolationForest(contamination=0.10, random_state=10)    
        df['anomaly'] = model.fit_predict(df[['amount', 'cat_id']])
        anomalies_df = df[df['anomaly'] == -1]

        anomaly_list = []
        for _, row in anomalies_df.iterrows():
            anomaly_list.append({
                "transaction_id": row['id'],
                "amount": float(row['amount']),
                "category_name": row['cat_name'],
                "date": row['date'].strftime("%b %d, %Y"),
            })

        return jsonify({
            "message": "Anomaly check complete.", 
            "anomalies": anomaly_list
        }), 200
    except Exception:
        app.logger.error('Anomaly detection failed.')
        return jsonify({'message': 'Unable to analyze transactions right now.'}), 500
    finally:
        close_db_resources(conn, cur)



@app.route('/chat', methods=['POST'])
@jwt_required()
def chat():
    uid = get_jwt_identity()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'reply': 'A valid JSON object is required.'}), 400

    message = data.get('message')
    if not isinstance(message, str) or not message.strip():
        return jsonify({'reply': "Please ask a question!"}), 400
    message = message.strip()
    if len(message) > MAX_CHAT_MESSAGE_LENGTH:
        return jsonify({'reply': f'Message must be no more than {MAX_CHAT_MESSAGE_LENGTH} characters.'}), 400

    conn = None
    cur = None
    try:
        conn = db()
        cur = conn.cursor()
        rate_count, reset_at = consume_chat_rate_limit(cur, uid)
        # Persist the atomic rate-limit update before any provider call.
        conn.commit()
        if rate_count > CHAT_RATE_LIMIT_REQUESTS:
            if reset_at.tzinfo is None:
                reset_at = reset_at.replace(tzinfo=datetime.timezone.utc)
            retry_after = max(
                1,
                math.ceil((reset_at - datetime.datetime.now(datetime.timezone.utc)).total_seconds()),
            )
            response = jsonify({'reply': 'Too many chat requests. Please wait before trying again.'})
            response.status_code = 429
            response.headers['Retry-After'] = str(retry_after)
            return response

        current_date = datetime.date.today()
        current_month = current_date.month
        current_year = current_date.year
        cur.execute("""
            select sum(amount) 
            from transactions 
            where user_id=%s
              and extract(month from time_details)=%s
              and extract(year from time_details)=%s
        """, (uid, current_month, current_year))
        total=cur.fetchone()[0] or 0
        cur.execute("""
            select c.name, sum(t.amount) from transactions t
            join categories c on t.category_id = c.category_id
            where t.user_id = %s
              and extract(month from t.time_details) = %s
              and extract(year from t.time_details) = %s
            group by c.name 
            order by sum(t.amount) DESC 
            limit 3;
        """, (uid, current_month, current_year))
        top_catg = cur.fetchall()
        cat_text = ", ".join([f"{r[0]} (₹{r[1]})" for r in top_catg]) if top_catg else "None yet"
        # Release the database transaction before waiting on the Gemini service.
        conn.commit()

        prompt = f"""
        You are 'FinBot', a helpful, highly intelligent financial assistant built into the FinTracker app.
        
        The user has asked: "{message}"
        
        Here is the user's real-time data for this month:
        - Total Spent: ₹{total}
        - Top 3 Spending Categories: {cat_text}
        
        Rules for your response:
        - Answer their question directly using the data provided.
        - Be conversational, brief, and friendly. 
        - Do NOT use markdown asterisks or bolding. Keep it clean text.
        - Maximum 2 or 3 short sentences.
        """
        try:
            if gemini_client is None:
                raise GeminiResponseUnavailable()
            ai_response = gemini_client.models.generate_content(
                model=GEMINI_CHAT_MODEL,
                contents=prompt,
            )
            response_text = getattr(ai_response, 'text', None)
            if (
                not isinstance(response_text, str)
                or not response_text.strip()
                or len(response_text) > MAX_CHAT_RESPONSE_LENGTH
            ):
                raise GeminiResponseUnavailable()
            reply = response_text.strip()
        except Exception as exc:
            log_gemini_failure(exc)
            reply = "I'm analyzing a lot of data right now and my circuits are a bit busy! But looking at your profile, your total spend is ₹" + str(total) + "."

        return jsonify({'reply': reply}), 200
    except Exception:
        app.logger.error("FinBot database operation failed.")
        return jsonify({'reply': "Sorry, I am having trouble connecting to your bank vault right now!"}), 500
    finally:
        close_db_resources(conn, cur)



if __name__=="__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0",port=port,debug=debug_enabled)
