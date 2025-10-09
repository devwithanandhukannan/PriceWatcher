import os
from flask import Flask, render_template, request, redirect, url_for, flash, session
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from flask_mail import Mail, Message
from dotenv import load_dotenv
import time
from sqlalchemy import func, and_, desc, text
from datetime import datetime, timedelta

from models import db, User, Product, AdminLog, PriceAlert 
from utils import fetch_price, check_price_changes, batch_check_price_changes

# ------------------ LOAD ENV ------------------
load_dotenv()

# ------------------ FLASK APP ------------------
app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY")

# ------------------ DATABASE ------------------
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///noticart.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
db.init_app(app)

def log_admin_action(action, user_email=None, details=None):
    """Log admin actions for audit trail"""
    try:
        log_entry = AdminLog(
            action=action,
            user_email=user_email,
            ip_address=request.remote_addr,
            details=details
        )
        db.session.add(log_entry)
        db.session.commit()
    except Exception as e:
        print(f"Error logging admin action: {e}")

# ------------------ DATABASE MANAGEMENT ------------------
@app.route("/recreate_db")
def recreate_db():
    """⚠️ WARNING: This will delete all data and recreate the database"""
    try:
        import os
        
        # Close all connections
        db.session.close()
        
        # Delete the existing database file
        db_path = "noticart.db"
        if os.path.exists(db_path):
            os.remove(db_path)
            
        # Recreate all tables with the new schema
        with app.app_context():
            db.create_all()
        
        return "Database recreated successfully! All old data has been deleted."
        
    except Exception as e:
        return f"Error recreating database: {e}"

@app.route("/update_db")
def update_db():
    """One-time route to add new columns to existing database"""
    try:
        # Check if columns already exist
        result = db.engine.execute(text("PRAGMA table_info(product)"))
        columns = [row[1] for row in result]
        
        messages = []
        
        if 'last_checked_price' not in columns:
            db.engine.execute(text('ALTER TABLE product ADD COLUMN last_checked_price FLOAT'))
            messages.append("Added last_checked_price column")
        else:
            messages.append("last_checked_price column already exists")
            
        if 'last_checked_at' not in columns:
            db.engine.execute(text('ALTER TABLE product ADD COLUMN last_checked_at DATETIME'))
            messages.append("Added last_checked_at column")
        else:
            messages.append("last_checked_at column already exists")
        
        return f"Database update completed! {'; '.join(messages)}"
        
    except Exception as e:
        return f"Error updating database: {e}"

# ------------------ FLASK-LOGIN ------------------
login_manager = LoginManager(app)
login_manager.login_view = "login"

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# ------------------ FLASK-MAIL ------------------
app.config['MAIL_SERVER'] = os.getenv("MAIL_SERVER")
app.config['MAIL_PORT'] = int(os.getenv("MAIL_PORT", 587))
app.config['MAIL_USE_TLS'] = os.getenv("MAIL_USE_TLS", "True") == "True"
app.config['MAIL_USERNAME'] = os.getenv("MAIL_USERNAME")
app.config['MAIL_PASSWORD'] = os.getenv("MAIL_PASSWORD")

mail = Mail(app)

# ------------------ PUBLIC ROUTES ------------------
@app.route("/")
def home():
    return render_template("home.html")

@app.route("/about")
def about():
    return render_template("about.html")

# ------------------ AUTH ROUTES ------------------
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form["email"]
        phone = request.form["phone"]
        password = request.form["password"]
        confirm = request.form["confirm_password"]

        if password != confirm:
            flash("Passwords do not match!", "danger")
            return redirect(url_for("register"))

        if User.query.filter((User.email==email) | (User.phone==phone)).first():
            flash("Email or phone already registered!", "warning")
            return redirect(url_for("register"))

        hashed_pw = generate_password_hash(password)
        new_user = User(email=email, phone=phone, password=hashed_pw)
        db.session.add(new_user)
        db.session.commit()

        flash("Registration successful! Please login.", "success")
        return redirect(url_for("login"))

    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"]
        password = request.form["password"]

        user = User.query.filter_by(email=email).first()
        if user and check_password_hash(user.password, password):
            # Update last login time
            user.last_login = datetime.utcnow()
            db.session.commit()
            
            login_user(user)
            log_admin_action("User logged in", user_email=email)
            return redirect(url_for("dashboard"))
        else:
            log_admin_action("Failed login attempt", user_email=email)
            flash("Invalid login!", "danger")

    return render_template("login.html")

@app.route("/logout")
def logout():
    logout_user()
    return redirect(url_for("home"))

# ------------------ USER DASHBOARD ------------------
@app.route("/dashboard")
@login_required
def dashboard():
    return render_template("dashboard.html")

@app.route("/addproduct", methods=["GET", "POST"])
@login_required
def addproduct():
    if request.method == "POST":
        name = request.form["product_name"]
        url = request.form["product_url"]
        price = request.form["desired_price"]

        new_product = Product(
            name=name,
            url=url,
            desired_price=float(price),
            user_id=current_user.id,
        )
        db.session.add(new_product)
        db.session.commit()

        flash("Product added for tracking!", "success")
        return redirect(url_for("trackingdetails"))

    return render_template("addproduct.html")

@app.route("/trackingdetails")
@login_required
def trackingdetails():
    products = Product.query.filter_by(user_id=current_user.id).all()
    return render_template("trackingdetails.html", products=products)

@app.route("/notifications")
@login_required
def notifications():
    products = Product.query.filter_by(user_id=current_user.id).all()
    
    if not products:
        flash("No products being tracked. Add some products first!", "info")
        return render_template("notifications.html", price_drops=[], target_reached=[], all_products=[])

    print(f"\n{'='*50}")
    print(f"Checking price changes for user: {current_user.email}")
    print(f"Total products to check: {len(products)}")
    print(f"{'='*50}\n")

    # Check all products for price changes
    all_results = batch_check_price_changes(products, db.session, delay=3)

    # Separate into different categories
    price_drops = []
    target_reached = []
    price_increases = []
    all_product_status = []

    email_sent_count = 0

    for result in all_results:
        if result:
            all_product_status.append(result)

            # PRICE DROP
            if result["price_dropped"]:
                price_drops.append(result)
                try:
                    send_price_drop_email(current_user.email, result)

                    # 🔹 Log to DB
                    alert = PriceAlert(
                        product_id=result["id"],
                        user_id=current_user.id,
                        old_price=result.get("previous_price"),
                        new_price=result["current_price"],
                        alert_type="price_drop",
                        email_sent=True
                    )
                    db.session.add(alert)
                    db.session.commit()

                    email_sent_count += 1
                    print(f"✅ Price drop email sent for {result['name']}")
                except Exception as e:
                    print(f"❌ Error sending email for {result['name']}: {e}")

            # TARGET REACHED
            if result["reached_target"]:
                target_reached.append(result)
                if not result["price_dropped"]:  # avoid duplicate logging
                    try:
                        send_target_reached_email(current_user.email, result)

                        # 🔹 Log to DB
                        alert = PriceAlert(
                            product_id=result["id"],
                            user_id=current_user.id,
                            old_price=result.get("previous_price"),
                            new_price=result["current_price"],
                            alert_type="target_reached",
                            email_sent=True
                        )
                        db.session.add(alert)
                        db.session.commit()

                        email_sent_count += 1
                        print(f"✅ Target reached email sent for {result['name']}")
                    except Exception as e:
                        print(f"❌ Error sending target email for {result['name']}: {e}")

            if result["price_increased"]:
                price_increases.append(result)

    # Summary messages
    if price_drops:
        flash(f"🎉 {len(price_drops)} product(s) dropped in price!", "success")
    if target_reached:
        flash(f"🎯 {len(target_reached)} product(s) reached your target price!", "success")
    if email_sent_count > 0:
        flash(f"📧 {email_sent_count} email notification(s) sent!", "info")
    if not price_drops and not target_reached:
        flash("No price drops detected this time. Keep monitoring!", "info")

    return render_template(
        "notifications.html",
        price_drops=price_drops,
        target_reached=target_reached,
        price_increases=price_increases,
        all_products=all_product_status
    )

@app.route("/check_single_product/<int:product_id>")
@login_required
def check_single_product(product_id):
    """Check price for a single product"""
    product = Product.query.filter_by(id=product_id, user_id=current_user.id).first()
    
    if not product:
        flash("Product not found!", "danger")
        return redirect(url_for("trackingdetails"))
    
    result = check_price_changes(product, db.session)
    
    if result and result["price_dropped"]:
        flash(f"Price drop detected for {product.name}! New price: ₹{result['current_price']}", "success")
        
        # 🔹 Log to database
        try:
            alert = PriceAlert(
                product_id=product.id,
                user_id=current_user.id,
                old_price=result.get("previous_price"),
                new_price=result["current_price"],
                alert_type="price_drop",
                email_sent=False
            )
            db.session.add(alert)
            db.session.commit()
            
            # Send email
            send_price_drop_email(current_user.email, result)
            alert.email_sent = True
            db.session.commit()
            flash("Email notification sent!", "success")
            
        except Exception as e:
            print(f"Error logging/sending price alert: {e}")
            flash(f"Could not send email: {e}", "warning")
            
    elif result and result["reached_target"]:
        flash(f"Target price reached for {product.name}! Current price: ₹{result['current_price']}", "success")
        
        # 🔹 Log to database
        try:
            alert = PriceAlert(
                product_id=product.id,
                user_id=current_user.id,
                old_price=result.get("previous_price"),
                new_price=result["current_price"],
                alert_type="target_reached",
                email_sent=False
            )
            db.session.add(alert)
            db.session.commit()
            
            # Send email
            send_target_reached_email(current_user.email, result)
            alert.email_sent = True
            db.session.commit()
            flash("Email notification sent!", "success")
            
        except Exception as e:
            print(f"Error logging/sending target alert: {e}")
            flash(f"Could not send email: {e}", "warning")
            
    elif result:
        flash(f"Price checked for {product.name}. Current price: ₹{result['current_price']}", "info")
    else:
        flash(f"Could not fetch price for {product.name}. Please check the URL or try again later.", "warning")
    
    return redirect(url_for("trackingdetails"))

# ------------------ ADMIN ROUTES ------------------
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        email = request.form["email"]
        password = request.form["password"]
        if email == os.getenv("ADMIN_EMAIL") and password == os.getenv("ADMIN_PASSWORD"):
            session["admin"] = True
            log_admin_action("Admin logged in", user_email=email)
            return redirect(url_for("admin_dashboard"))
        else:
            log_admin_action("Failed admin login attempt", user_email=email)
            flash("Invalid credentials", "danger")
    return render_template("admin_login.html")

@app.route("/admin/dashboard")
def admin_dashboard():
    if not session.get("admin"):
        flash("Unauthorized access!", "danger")
        return redirect(url_for("admin_login"))
    
    try:
        # Get current date ranges
        now = datetime.utcnow()
        today_start = datetime(now.year, now.month, now.day)
        week_ago = now - timedelta(days=7)
        month_ago = now - timedelta(days=30)
        
        # User Statistics
        total_users = User.query.count()
        users_today = User.query.filter(User.created_at >= today_start).count()
        users_this_week = User.query.filter(User.created_at >= week_ago).count()
        users_this_month = User.query.filter(User.created_at >= month_ago).count()
        
        # Product Statistics
        total_products = Product.query.count()
        products_today = Product.query.filter(Product.created_at >= today_start).count()
        products_this_week = Product.query.filter(Product.created_at >= week_ago).count()
        products_this_month = Product.query.filter(Product.created_at >= month_ago).count()
        
        # Price Alert Statistics
        total_alerts = PriceAlert.query.count()
        alerts_today = PriceAlert.query.filter(PriceAlert.created_at >= today_start).count()
        alerts_this_week = PriceAlert.query.filter(PriceAlert.created_at >= week_ago).count()
        
        # Recent Activity
        recent_users = User.query.order_by(desc(User.created_at)).limit(5).all()
        recent_products = Product.query.order_by(desc(Product.created_at)).limit(5).all()
        recent_alerts = PriceAlert.query.order_by(desc(PriceAlert.created_at)).limit(5).all()
        
        # Top Users (by number of products tracked)
        top_users = db.session.query(
            User.email,
            func.count(Product.id).label('product_count')
        ).join(Product).group_by(User.id).order_by(desc('product_count')).limit(5).all()
        
        # System Health
        products_with_errors = Product.query.filter(Product.last_checked_price.is_(None)).count()
        active_trackers = Product.query.filter(Product.last_checked_price.isnot(None)).count()
        
        stats = {
            'users': {
                'total': total_users,
                'today': users_today,
                'week': users_this_week,
                'month': users_this_month
            },
            'products': {
                'total': total_products,
                'today': products_today,
                'week': products_this_week,
                'month': products_this_month
            },
            'alerts': {
                'total': total_alerts,
                'today': alerts_today,
                'week': alerts_this_week
            },
            'system': {
                'active_trackers': active_trackers,
                'error_trackers': products_with_errors,
                'health_percentage': round((active_trackers / total_products * 100) if total_products > 0 else 0, 1)
            }
        }
        
        log_admin_action("Accessed admin dashboard")
        
        return render_template("admin_dashboard.html", 
                             stats=stats,
                             recent_users=recent_users,
                             recent_products=recent_products,
                             recent_alerts=recent_alerts,
                             top_users=top_users)
                             
    except Exception as e:
        flash(f"Error loading dashboard: {str(e)}", "danger")
        return render_template("admin_dashboard.html", stats={})

@app.route("/admin/users")
def admin_users():
    """View and manage users"""
    if not session.get("admin"):
        return redirect(url_for("admin_login"))
    
    try:
        users = User.query.order_by(desc(User.created_at)).all()
        
        # Add product count for each user
        users_data = []
        for user in users:
            product_count = Product.query.filter_by(user_id=user.id).count()
            alert_count = PriceAlert.query.filter_by(user_id=user.id).count()
            users_data.append({
                'user': user,
                'product_count': product_count,
                'alert_count': alert_count
            })
        
        log_admin_action("Viewed user management")
        
        return render_template("admin_users.html", users_data=users_data)
        
    except Exception as e:
        flash(f"Error loading users: {str(e)}", "danger")
        return redirect(url_for("admin_dashboard"))

@app.route("/admin/products")
def admin_products():
    """View all tracked products"""
    if not session.get("admin"):
        return redirect(url_for("admin_login"))
    
    try:
        products = db.session.query(Product, User.email).join(User).order_by(desc(Product.created_at)).all()
        
        log_admin_action("Viewed product management")
        
        return render_template("admin_products.html", products=products)
        
    except Exception as e:
        flash(f"Error loading products: {str(e)}", "danger")
        return redirect(url_for("admin_dashboard"))

@app.route("/admin/alerts")
def admin_alerts():
    """View price alerts history"""
    if not session.get("admin"):
        return redirect(url_for("admin_login"))
    
    try:
        alerts = db.session.query(PriceAlert, Product.name, User.email).join(
            Product, PriceAlert.product_id == Product.id
        ).join(
            User, PriceAlert.user_id == User.id
        ).order_by(desc(PriceAlert.created_at)).limit(100).all()
        
        log_admin_action("Viewed price alerts")
        
        return render_template("admin_alerts.html", alerts=alerts)
        
    except Exception as e:
        flash(f"Error loading alerts: {str(e)}", "danger")
        return redirect(url_for("admin_dashboard"))

@app.route("/admin/logs")
def admin_logs():
    if "admin" not in session:
        return redirect(url_for("admin_login"))
    
    try:
        # Get recent admin logs
        logs = AdminLog.query.order_by(desc(AdminLog.timestamp)).limit(50).all()
        
        # Format logs for display
        formatted_logs = []
        for log in logs:
            formatted_logs.append({
                "time": log.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                "action": log.action,
                "user": log.user_email or "System",
                "ip": log.ip_address,
                "details": log.details
            })
        
        log_admin_action("Viewed admin logs")
        
        return render_template("admin_logs.html", logs=formatted_logs)
        
    except Exception as e:
        flash(f"Error loading logs: {str(e)}", "danger")
        return render_template("admin_logs.html", logs=[])

@app.route("/reports")
def reports():
    if not session.get("admin"):
        flash("Unauthorized access!", "danger")
        return redirect(url_for("admin_login"))
    
    try:
        # 🔹 FIXED: Use datetime instead of date for better comparison
        now = datetime.utcnow()
        today_start = datetime(now.year, now.month, now.day)
        week_ago = now - timedelta(days=7)
        
        reports_data = []
        
        # User Registration Report
        new_users_today = User.query.filter(User.created_at >= today_start).count()
        new_users_week = User.query.filter(User.created_at >= week_ago).count()
        reports_data.append({
            "id": 1,
            "title": "User Registrations",
            "details": f"{new_users_today} users registered today, {new_users_week} this week"
        })
        
        # Product Tracking Report
        new_products_today = Product.query.filter(Product.created_at >= today_start).count()
        new_products_week = Product.query.filter(Product.created_at >= week_ago).count()
        reports_data.append({
            "id": 2,
            "title": "Products Added",
            "details": f"{new_products_today} products added today, {new_products_week} this week"
        })
        
        # 🔹 FIXED: Price Drop Report - Include ALL alert types with breakdown
        price_drops_today = PriceAlert.query.filter(
            PriceAlert.created_at >= today_start
        ).count()
        
        price_drops_week = PriceAlert.query.filter(
            PriceAlert.created_at >= week_ago
        ).count()
        
        # Get breakdown by type (for this week)
        alert_breakdown = db.session.query(
            PriceAlert.alert_type,
            func.count(PriceAlert.id).label('count')
        ).filter(
            PriceAlert.created_at >= week_ago
        ).group_by(PriceAlert.alert_type).all()
        
        breakdown_text = ", ".join([f"{count} {atype}" for atype, count in alert_breakdown]) if alert_breakdown else "none"
        
        reports_data.append({
            "id": 3,
            "title": "Price Drops Detected",
            "details": f"{price_drops_today} alerts today, {price_drops_week} this week ({breakdown_text})"
        })
        
        # Email Report
        emails_sent_today = PriceAlert.query.filter(
            PriceAlert.created_at >= today_start,
            PriceAlert.email_sent == True
        ).count()
        
        emails_sent_week = PriceAlert.query.filter(
            PriceAlert.created_at >= week_ago,
            PriceAlert.email_sent == True
        ).count()
        
        reports_data.append({
            "id": 4,
            "title": "Email Notifications",
            "details": f"{emails_sent_today} emails sent today, {emails_sent_week} this week"
        })
        
        # System Health Report
        total_products = Product.query.count()
        working_trackers = Product.query.filter(Product.last_checked_price.isnot(None)).count()
        failed_trackers = total_products - working_trackers
        reports_data.append({
            "id": 5,
            "title": "System Health",
            "details": f"{working_trackers}/{total_products} trackers working, {failed_trackers} failed"
        })
        
        log_admin_action("Viewed reports")
        
        return render_template("reports.html", reports=reports_data)
        
    except Exception as e:
        flash(f"Error generating reports: {str(e)}", "danger")
        return render_template("reports.html", reports=[])

@app.route("/admin/notify", methods=["GET", "POST"])
def admin_notify():
    if "admin" not in session:
        return redirect(url_for("admin_login"))
    
    if request.method == "POST":
        try:
            # Get all active products with users
            products = db.session.query(Product, User).join(User).all()
            
            if not products:
                flash("No products found to check.", "warning")
                return redirect(url_for("admin_dashboard"))
            
            notifications_sent = 0
            users_notified = set()
            price_drops_found = []
            errors = []
            
            print(f"\n{'='*50}")
            print(f"Admin triggered bulk price check")
            print(f"Total products to check: {len(products)}")
            print(f"{'='*50}\n")
            
            # Check each product
            for product, user in products:
                try:
                    print(f"Checking {product.name} for user {user.email}")
                    
                    # Fetch current price
                    current_price = fetch_price(product.url)
                    
                    if current_price is None:
                        errors.append(f"Could not fetch price for {product.name}")
                        continue
                    
                    # Check if price is below desired price
                    if current_price <= product.desired_price:
                        price_drop_info = {
                            "product_name": product.name,
                            "product_url": product.url,
                            "user_email": user.email,
                            "user_id": user.id,
                            "product_id": product.id,
                            "desired_price": product.desired_price,
                            "current_price": current_price,
                            "savings": product.desired_price - current_price,
                            "percentage": ((product.desired_price - current_price) / product.desired_price) * 100
                        }
                        
                        price_drops_found.append(price_drop_info)
                        users_notified.add(user.email)
                        
                        # Send email notification
                        try:
                            send_admin_notification_email(user.email, price_drop_info)
                            notifications_sent += 1
                            
                            # 🔹 FIXED: Changed alert_type to 'price_drop' so it counts in reports
                            alert = PriceAlert(
                                product_id=product.id,
                                user_id=user.id,
                                old_price=product.last_checked_price or product.desired_price,
                                new_price=current_price,
                                alert_type='price_drop',  # Changed from 'admin_notification'
                                email_sent=True
                            )
                            db.session.add(alert)
                            
                        except Exception as e:
                            errors.append(f"Failed to send email to {user.email}: {str(e)}")
                    
                    # Update product's last checked price
                    product.last_checked_price = current_price
                    product.last_checked_at = datetime.utcnow()
                    
                    # Add small delay to avoid rate limiting
                    time.sleep(1)
                    
                except Exception as e:
                    errors.append(f"Error checking {product.name}: {str(e)}")
                    continue
            
            # Commit all updates
            db.session.commit()
            
            # Log admin action
            log_admin_action(
                "Bulk price check and notification",
                user_email=os.getenv("ADMIN_EMAIL"),
                details=f"Checked {len(products)} products, found {len(price_drops_found)} deals, notified {len(users_notified)} users"
            )
            
            # Prepare summary
            if price_drops_found:
                flash(f"✅ Successfully notified {len(users_notified)} users about {len(price_drops_found)} price drops!", "success")
            else:
                flash("No products found with prices below target.", "info")
            
            if errors:
                flash(f"⚠️ {len(errors)} errors occurred. Check logs for details.", "warning")
            
            # Store results in session for display
            session['notification_results'] = {
                'price_drops': price_drops_found,
                'users_notified': list(users_notified),
                'errors': errors,
                'timestamp': datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            
            return redirect(url_for('admin_notify_results'))
            
        except Exception as e:
            flash(f"Error during bulk notification: {str(e)}", "danger")
            log_admin_action("Failed bulk notification", details=str(e))
            return redirect(url_for("admin_dashboard"))
    
    # GET request - show notification form
    try:
        # Get statistics for the form
        total_products = Product.query.count()
        total_users = User.query.count()
        
        # Get products that are currently below target price
        potential_notifications = 0
        products = Product.query.all()
        for product in products:
            if product.last_checked_price and product.last_checked_price <= product.desired_price:
                potential_notifications += 1
        
        stats = {
            'total_products': total_products,
            'total_users': total_users,
            'potential_notifications': potential_notifications
        }
        
        return render_template("admin_notify.html", stats=stats)
        
    except Exception as e:
        flash(f"Error loading notification page: {str(e)}", "danger")
        return redirect(url_for("admin_dashboard"))

@app.route("/admin/notify/results")
def admin_notify_results():
    """Display results of bulk notification"""
    if "admin" not in session:
        return redirect(url_for("admin_login"))
    
    results = session.get('notification_results', None)
    if not results:
        flash("No notification results to display.", "info")
        return redirect(url_for("admin_dashboard"))
    
    # Clear results from session after displaying
    session.pop('notification_results', None)
    
    return render_template("admin_notify_results.html", results=results)

# ------------------ DEBUG ROUTES ------------------
@app.route("/admin/debug/price_alerts")
def debug_price_alerts():
    """Debug route to see all price alerts"""
    if not session.get("admin"):
        return "Unauthorized", 403
    
    try:
        # Get count by alert type
        alert_counts = db.session.query(
            PriceAlert.alert_type,
            func.count(PriceAlert.id).label('count')
        ).group_by(PriceAlert.alert_type).all()
        
        # Get recent alerts
        alerts = PriceAlert.query.order_by(desc(PriceAlert.created_at)).limit(50).all()
        
        output = "<html><head><style>"
        output += "body { font-family: Arial, sans-serif; padding: 20px; background-color: #f5f5f5; }"
        output += "h1, h2, h3 { color: #333; }"
        output += "table { border-collapse: collapse; width: 100%; background-color: white; margin: 20px 0; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }"
        output += "th { background-color: #4CAF50; color: white; padding: 12px; text-align: left; }"
        output += "td { padding: 10px; border-bottom: 1px solid #ddd; }"
        output += "tr:hover { background-color: #f5f5f5; }"
        output += "ul { background-color: white; padding: 20px; margin: 20px 0; border-radius: 5px; }"
        output += "li { padding: 5px 0; }"
        output += ".btn { display: inline-block; padding: 10px 20px; background-color: #007bff; color: white; text-decoration: none; border-radius: 5px; margin: 10px 5px; }"
        output += ".btn:hover { background-color: #0056b3; }"
        output += "</style></head><body>"
        
        output += "<h1>🔍 PriceAlert Debug Information</h1>"
        output += f"<h2>Total Records: {PriceAlert.query.count()}</h2>"
        
        # Show counts by type
        output += "<h3>Alert Counts by Type:</h3>"
        output += "<ul>"
        for alert_type, count in alert_counts:
            output += f"<li><strong>{alert_type}:</strong> {count}</li>"
        output += "</ul>"
        
        # Show recent alerts table
        output += "<h3>Recent 50 Alerts:</h3>"
        output += "<table>"
        output += "<tr>"
        output += "<th>ID</th><th>Product ID</th><th>User ID</th><th>Alert Type</th>"
        output += "<th>Old Price</th><th>New Price</th><th>Created At</th><th>Email Sent</th>"
        output += "</tr>"
        
        for alert in alerts:
            output += "<tr>"
            output += f"<td>{alert.id}</td>"
            output += f"<td>{alert.product_id}</td>"
            output += f"<td>{alert.user_id}</td>"
            output += f"<td><strong>{alert.alert_type}</strong></td>"
            output += f"<td>₹{alert.old_price:.2f if alert.old_price else 'N/A'}</td>"
            output += f"<td>₹{alert.new_price:.2f if alert.new_price else 'N/A'}</td>"
            output += f"<td>{alert.created_at.strftime('%Y-%m-%d %H:%M:%S')}</td>"
            output += f"<td>{'✅ Yes' if alert.email_sent else '❌ No'}</td>"
            output += "</tr>"
        
        output += "</table>"
        
        output += "<br><a href='/reports' class='btn'>← Back to Reports</a>"
        output += "<a href='/admin/dashboard' class='btn'>Admin Dashboard</a>"
        output += "</body></html>"
        
        return output
        
    except Exception as e:
        return f"<h2>Error:</h2><pre>{e}</pre>"

@app.route("/admin/quick_diagnosis")
def quick_diagnosis():
    """Quick check of database state"""
    if not session.get("admin"):
        return "Unauthorized", 403
    
    try:
        result = db.session.execute(text("""
            SELECT 
                alert_type,
                COUNT(*) as count,
                DATE(created_at) as date
            FROM price_alert
            GROUP BY alert_type, DATE(created_at)
            ORDER BY created_at DESC
        """))
        
        output = "<html><head><style>"
        output += "body { font-family: Arial, sans-serif; padding: 20px; background-color: #f5f5f5; }"
        output += "table { border-collapse: collapse; width: 100%; background-color: white; margin: 20px 0; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }"
        output += "th { background-color: #4CAF50; color: white; padding: 12px; text-align: left; }"
        output += "td { padding: 10px; border-bottom: 1px solid #ddd; }"
        output += "tr:hover { background-color: #f5f5f5; }"
        output += ".btn { display: inline-block; padding: 10px 20px; background-color: #007bff; color: white; text-decoration: none; border-radius: 5px; margin: 10px 5px; }"
        output += "</style></head><body>"
        
        output += "<h2>📊 PriceAlert Summary by Date and Type</h2>"
        output += "<table><tr><th>Alert Type</th><th>Count</th><th>Date</th></tr>"
        
        for row in result:
            output += f"<tr><td><strong>{row[0]}</strong></td><td>{row[1]}</td><td>{row[2]}</td></tr>"
        
        output += "</table>"
        
        total = db.session.execute(text("SELECT COUNT(*) FROM price_alert")).scalar()
        output += f"<h3>Total Records: {total}</h3>"
        
        output += "<a href='/reports' class='btn'>← Back to Reports</a>"
        output += "<a href='/admin/debug/price_alerts' class='btn'>Detailed View</a>"
        output += "</body></html>"
        
        return output
        
    except Exception as e:
        return f"<h2>Error:</h2><pre>{e}</pre>"

@app.route("/debug/check_url", methods=["POST"])
@login_required
def debug_check_url():
    """Debug route to check what's returned from a URL"""
    url = request.form.get("url")
    if url:
        price = fetch_price(url)
        return f"Price fetched: {price}"
    return "No URL provided"

# ------------------ EMAIL FUNCTIONS ------------------
def send_price_drop_email(user_email, result):
    """Send email notification for any price drop"""
    with app.app_context():
        if result.get("is_first_check", False):
            subject = f"📊 Price Tracking Started: {result['name']}"
            body_text = f"Started tracking {result['name']} at ₹{result['current_price']:.2f}"
        else:
            subject = f"📉 Price Drop Alert: {result['name']} - Down ₹{result.get('drop_amount', 0):.2f}!"
            body_text = (
                f"Great news! The price dropped!\n\n"
                f"📦 Product: {result['name']}\n"
                f"📉 Previous Price: ₹{result.get('previous_price', 0):.2f}\n"
                f"💰 New Price: ₹{result['current_price']:.2f}\n"
                f"💵 You save: ₹{result.get('drop_amount', 0):.2f} ({result.get('drop_percentage', 0):.1f}% off!)\n"
                f"🎯 Your target: ₹{result['desired_price']:.2f}\n"
                f"\n🛒 Check it out: {result['url']}"
            )
        
        msg = Message(
            subject=subject,
            sender=app.config['MAIL_USERNAME'],
            recipients=[user_email],
            body=body_text
        )
        mail.send(msg)

def send_target_reached_email(user_email, result):
    """Send email when target price is reached"""
    with app.app_context():
        msg = Message(
            subject=f"🎯 Target Reached: {result['name']} - Buy Now!",
            sender=app.config['MAIL_USERNAME'],
            recipients=[user_email],
            body=(
                f"Your target price has been reached!\n\n"
                f"📦 Product: {result['name']}\n"
                f"💰 Current Price: ₹{result['current_price']:.2f}\n"
                f"🎯 Your Target: ₹{result['desired_price']:.2f}\n"
                f"\n🛒 Buy now: {result['url']}"
            )
        )
        mail.send(msg)

def send_admin_notification_email(user_email, price_drop_info):
    """Send bulk notification email from admin"""
    with app.app_context():
        msg = Message(
            subject=f"🎉 Price Alert: {price_drop_info['product_name']} - Now at Target Price!",
            sender=app.config['MAIL_USERNAME'],
            recipients=[user_email],
        )
        
        msg.body = f"""
Hello!

Great news! A product you're tracking has reached or dropped below your target price.

📦 Product: {price_drop_info['product_name']}
💰 Current Price: ₹{price_drop_info['current_price']:.2f}
🎯 Your Target: ₹{price_drop_info['desired_price']:.2f}
💵 You Save: ₹{price_drop_info['savings']:.2f} ({price_drop_info['percentage']:.1f}% off!)

🛒 Buy now: {price_drop_info['product_url']}

This is a system-wide price check notification from PriceTracker Admin.

Happy Shopping!
- PriceTracker Team
        """
        
        msg.html = f"""
        <html>
            <body style="font-family: Arial, sans-serif; padding: 20px; background-color: #f4f4f4;">
                <div style="max-width: 600px; margin: 0 auto; background-color: white; padding: 30px; border-radius: 10px; box-shadow: 0 2px 10px rgba(0,0,0,0.1);">
                    <h2 style="color: #27ae60; border-bottom: 2px solid #27ae60; padding-bottom: 10px;">
                        🎉 Price Drop Alert!
                    </h2>
                    
                    <p style="font-size: 16px; color: #2c3e50;">
                        Great news! A product you're tracking has reached your target price.
                    </p>
                    
                    <div style="background-color: #ecf9ec; padding: 20px; border-radius: 8px; margin: 20px 0; border-left: 4px solid #27ae60;">
                        <h3 style="color: #27ae60; margin-top: 0;">
                            {price_drop_info['product_name']}
                        </h3>
                        
                        <table style="width: 100%; margin-top: 15px;">
                            <tr>
                                <td style="padding: 5px 0;">
                                    <strong>Current Price:</strong>
                                </td>
                                <td style="padding: 5px 0; text-align: right;">
                                    <span style="font-size: 24px; color: #27ae60; font-weight: bold;">
                                        ₹{price_drop_info['current_price']:.2f}
                                    </span>
                                </td>
                            </tr>
                            <tr>
                                <td style="padding: 5px 0;">
                                    <strong>Your Target:</strong>
                                </td>
                                <td style="padding: 5px 0; text-align: right;">
                                    <span style="text-decoration: line-through; color: #7f8c8d;">
                                        ₹{price_drop_info['desired_price']:.2f}
                                    </span>
                                </td>
                            </tr>
                            <tr>
                                <td style="padding: 5px 0;">
                                    <strong>You Save:</strong>
                                </td>
                                <td style="padding: 5px 0; text-align: right;">
                                    <span style="color: #e74c3c; font-weight: bold;">
                                        ₹{price_drop_info['savings']:.2f} ({price_drop_info['percentage']:.1f}% off!)
                                    </span>
                                </td>
                            </tr>
                        </table>
                    </div>
                    
                    <div style="text-align: center; margin: 30px 0;">
                        <a href="{price_drop_info['product_url']}" 
                           style="display: inline-block; background-color: #3498db; color: white; padding: 15px 40px; text-decoration: none; border-radius: 5px; font-size: 18px; font-weight: bold;">
                            🛒 Buy Now
                        </a>
                    </div>
                    
                    <div style="background-color: #fff3cd; padding: 15px; border-radius: 5px; border-left: 4px solid #ffc107;">
                        <p style="margin: 0; color: #856404;">
                            <strong>⚡ Admin Notification:</strong> This is a system-wide price check performed by PriceTracker Admin.
                        </p>
                    </div>
                    
                    <p style="color: #7f8c8d; font-size: 12px; margin-top: 30px; text-align: center;">
                        This email was sent by PriceTracker Admin Team<br>
                        Happy Shopping! 🛍️
                    </p>
                </div>
            </body>
        </html>
        """
        
        mail.send(msg)

# ------------------ TEST EMAIL ------------------
@app.route("/send_test_email")
def send_test_email():
    try:
        msg = Message(
            subject="✅ Flask Mail Test",
            sender=app.config['MAIL_USERNAME'],
            recipients=[os.getenv("ADMIN_EMAIL")],
            body="This is a test email from your Flask app."
        )
        mail.send(msg)
        return "📧 Test email sent! Check your inbox."
    except Exception as e:
        return f"❌ Error sending email: {e}"

# ------------------ MAIN ------------------
if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    app.run(debug=True)