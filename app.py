from werkzeug.security import check_password_hash, generate_password_hash
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

import os
from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for, session
)
from db import get_db_connection


app = Flask(__name__, template_folder="template")
app.secret_key = os.environ.get(
    "FLASK_SECRET_KEY",
    "nature-sip-local-secret-change-this-before-deployment"
)

def login_required(view_function):
    @wraps(view_function)
    def wrapped_view(*args, **kwargs):
        if "admin_id" not in session:
            return redirect(url_for("login"))
        return view_function(*args, **kwargs)
    return wrapped_view


@app.route("/", methods=["GET", "POST"])
def login():
    error = ""

    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            "SELECT admin_id, username, password FROM Admin WHERE username = %s",
            (username,)
        )
        admin = cursor.fetchone()

        password_matches = False

        if admin:
            stored_password = admin["password"]

            try:
                password_matches = check_password_hash(stored_password, password)
            except (ValueError, TypeError):
                password_matches = False

            if not password_matches and stored_password == password:
                password_matches = True
                cursor.execute(
                    "UPDATE Admin SET password = %s WHERE admin_id = %s",
                    (generate_password_hash(password), admin["admin_id"])
                )
                connection.commit()

        cursor.close()
        connection.close()

        if admin and password_matches:
            session["admin_id"] = admin["admin_id"]
            session["admin_username"] = admin["username"]
            return redirect(url_for("dashboard"))

        error = "Incorrect username or password."

    return render_template("login.html", error=error)

@app.route("/dashboard")
@login_required
def dashboard():
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute("""
        SELECT COALESCE(SUM(total_amount), 0) AS today_sales,
               COUNT(*) AS today_bills
        FROM Bill
        WHERE DATE(bill_date) = CURDATE()
    """)
    sales_summary = cursor.fetchone()

    cursor.execute("""
        SELECT COALESCE(SUM(amount), 0) AS today_expenses
        FROM Expense
        WHERE DATE(expense_date) = CURDATE()
    """)
    expense_summary = cursor.fetchone()

    cursor.execute("""
        SELECT COUNT(*) AS low_stock_count
        FROM Raw_Material
        WHERE stock_qty <= threshold
    """)
    stock_summary = cursor.fetchone()

    cursor.close()
    connection.close()

    return render_template(
        "dashboard.html",
        admin_username=session["admin_username"],
        today_sales=sales_summary["today_sales"],
        today_bills=sales_summary["today_bills"],
        today_expenses=expense_summary["today_expenses"],
        low_stock_count=stock_summary["low_stock_count"]
    )

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/products", methods=["GET", "POST"])
@login_required
def products():
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    if request.method == "POST":
        action = request.form.get("action")

        if action == "add":
            name = request.form["name"].strip()
            category = request.form["category"]
            size = request.form["size"]
            price = request.form["price"]
            stock = request.form["stock"]

            cursor.execute(
                """
                INSERT INTO Product
                    (name, category, size, price, stock, is_active)
                VALUES (%s, %s, %s, %s, %s, 1)
                """,
                (name, category, size, price, stock)
            )

        elif action == "edit":
            product_id = request.form["product_id"]
            name = request.form["name"].strip()
            category = request.form["category"]
            size = request.form["size"]
            price = request.form["price"]
            stock = request.form["stock"]

            cursor.execute(
                """
                UPDATE Product
                SET name=%s, category=%s, size=%s, price=%s, stock=%s
                WHERE product_id=%s AND is_active=1
                """,
                (name, category, size, price, stock, product_id)
            )

        elif action == "delete":
            product_id = request.form["product_id"]
            cursor.execute(
                """
                UPDATE Product
                SET is_active=0
                WHERE product_id=%s AND is_active=1
                """,
                (product_id,)
            )

        connection.commit()
        cursor.close()
        connection.close()
        return redirect(url_for("products"))

    cursor.execute(
        """
        SELECT product_id, name, category, size, price, stock
        FROM Product
        WHERE is_active=1
        ORDER BY category, name, size
        """
    )
    product_list = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template("products.html", products=product_list)


@app.route("/billing", methods=["GET", "POST"])
@login_required
def billing():
    message = ""
    cart = session.get("bill_cart", {})

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    if request.method == "POST":
        action = request.form.get("action", "")

        if action == "add_item":
            try:
                product_id = int(request.form.get("product_id", ""))
                quantity = int(request.form.get("quantity", "1"))

                if quantity < 1:
                    message = "Quantity must be at least 1."
                else:
                    cursor.execute(
                        """
                        SELECT product_id, name, size, stock
                        FROM Product
                        WHERE product_id = %s AND is_active = 1
                        """,
                        (product_id,)
                    )
                    product = cursor.fetchone()

                    if not product:
                        message = "That product is unavailable."
                    else:
                        current_in_cart = int(cart.get(str(product_id), 0))
                        new_quantity = current_in_cart + quantity

                        if new_quantity > int(product["stock"]):
                            message = (
                                f"Only {product['stock']} unit(s) of "
                                f"{product['name']} are in stock."
                            )
                        else:
                            cart[str(product_id)] = new_quantity
                            session["bill_cart"] = cart
                            session.modified = True
                            return redirect(url_for("billing"))

            except (ValueError, TypeError):
                message = "Choose a product and enter a valid quantity."

        elif action == "remove_item":
            product_id = request.form.get("product_id", "")
            cart.pop(str(product_id), None)
            session["bill_cart"] = cart
            session.modified = True
            return redirect(url_for("billing"))

        elif action == "generate_bill":
            try:
                customer_id = int(request.form.get("customer_id", ""))
                payment_method = request.form.get("payment_method", "").strip()

                if payment_method not in ("Cash", "UPI", "Card"):
                    message = "Choose Cash, UPI, or Card."
                elif not cart:
                    message = "Add at least one product to the bill."
                else:
                    connection.start_transaction()
                    total_amount = 0
                    bill_products = []

                    for product_id_text, quantity_value in cart.items():
                        product_id = int(product_id_text)
                        quantity = int(quantity_value)

                        cursor.execute(
                            """
                            SELECT product_id, name, size, price, stock
                            FROM Product
                            WHERE product_id = %s AND is_active = 1
                            FOR UPDATE
                            """,
                            (product_id,)
                        )
                        product = cursor.fetchone()

                        if not product:
                            raise ValueError("A product in this bill is unavailable.")

                        if quantity < 1 or quantity > int(product["stock"]):
                            raise ValueError(
                                f"Not enough stock for {product['name']}."
                            )

                        line_total = product["price"] * quantity
                        total_amount += line_total
                        bill_products.append((product, quantity))

                    cursor.execute(
                        """
                        INSERT INTO Bill
                            (customer_id, bill_date, total_amount, payment_method)
                        VALUES (%s, NOW(), %s, %s)
                        """,
                        (customer_id, total_amount, payment_method)
                    )
                    bill_id = cursor.lastrowid

                    for product, quantity in bill_products:
                        cursor.execute(
                            """
                            INSERT INTO Bill_Details (bill_id, product_id, quantity)
                            VALUES (%s, %s, %s)
                            """,
                            (bill_id, product["product_id"], quantity)
                        )

                        cursor.execute(
                            """
                            UPDATE Product
                            SET stock = stock - %s
                            WHERE product_id = %s
                            """,
                            (quantity, product["product_id"])
                        )

                    connection.commit()
                    session.pop("bill_cart", None)

                    cursor.close()
                    connection.close()
                    return redirect(url_for("invoice", bill_id=bill_id))

            except (ValueError, TypeError) as error:
                connection.rollback()
                message = str(error)
            except Exception as error:
                connection.rollback()
                message = f"Could not create the bill: {error}"

    cursor.execute(
        """
        SELECT product_id, name, size, price, stock
        FROM Product
        WHERE is_active = 1 AND stock > 0
        ORDER BY category, name, size
        """
    )
    products = cursor.fetchall()

    cursor.execute(
        "SELECT customer_id, name FROM Customer ORDER BY customer_id"
    )
    customers = cursor.fetchall()

    cart_items = []
    cart_total = 0

    for product_id_text, quantity_value in cart.items():
        cursor.execute(
            """
            SELECT product_id, name, size, price, stock
            FROM Product
            WHERE product_id = %s AND is_active = 1
            """,
            (int(product_id_text),)
        )
        product = cursor.fetchone()

        if product:
            quantity = int(quantity_value)
            line_total = product["price"] * quantity
            cart_total += line_total
            cart_items.append({
                "product": product,
                "quantity": quantity,
                "line_total": line_total
            })

    cursor.close()
    connection.close()

    return render_template(
        "billing.html",
        products=products,
        customers=customers,
        cart_items=cart_items,
        cart_total=cart_total,
        message=message
    )

    
@app.route("/raw-materials", methods=["GET", "POST"])
@login_required
def raw_materials():
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    message = ""

    if request.method == "POST":
        action = request.form.get("action")

        if action == "add":
            name = request.form["name"].strip()
            quantity = float(request.form["quantity"])
            threshold = float(request.form["threshold"])

            cursor.execute(
                """
                INSERT INTO Raw_Material (name, stock_qty, threshold)
                VALUES (%s, %s, %s)
                """,
                (name, quantity, threshold)
            )
            connection.commit()

        elif action == "edit":
            material_id = request.form["material_id"]
            name = request.form["name"].strip()
            quantity = float(request.form["quantity"])
            threshold = float(request.form["threshold"])

            cursor.execute(
                """
                UPDATE Raw_Material
                SET name=%s, stock_qty=%s, threshold=%s
                WHERE material_id=%s
                """,
                (name, quantity, threshold, material_id)
            )
            connection.commit()

        elif action == "use":
            material_id = request.form["material_id"]
            used_quantity = float(request.form["used_quantity"])

            cursor.execute(
                """
                SELECT stock_qty
                FROM Raw_Material
                WHERE material_id=%s
                """,
                (material_id,)
            )
            material = cursor.fetchone()

            if not material:
                message = "Material was not found."
            elif used_quantity <= 0:
                message = "Enter an amount greater than zero."
            elif used_quantity > float(material["stock_qty"]):
                message = "You cannot use more than the available quantity."
            else:
                cursor.execute(
                    """
                    UPDATE Raw_Material
                    SET stock_qty = stock_qty - %s
                    WHERE material_id=%s
                    """,
                    (used_quantity, material_id)
                )
                connection.commit()

        elif action == "delete":
            material_id = request.form["material_id"]
            cursor.execute(
                "DELETE FROM Raw_Material WHERE material_id=%s",
                (material_id,)
            )
            connection.commit()

        cursor.close()
        connection.close()
        return redirect(url_for("raw_materials"))

    cursor.execute(
        "SELECT * FROM Raw_Material ORDER BY material_id"
    )
    materials = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template(
        "raw_materials.html",
        materials=materials,
        message=message
    )


@app.route("/expenses", methods=["GET", "POST"])
@login_required
def expenses():
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    if request.method == "POST":
        action = request.form.get("action")

        if action == "add":
            expense_type = request.form["type"].strip()
            amount = request.form["amount"]
            expense_date = request.form["expense_date"]

            cursor.execute(
                "INSERT INTO Expense (type, amount, expense_date) "
                "VALUES (%s, %s, %s)",
                (expense_type, amount, expense_date)
            )

        elif action == "edit":
            expense_id = request.form["expense_id"]
            expense_type = request.form["type"].strip()
            amount = request.form["amount"]
            expense_date = request.form["expense_date"]

            cursor.execute(
                "UPDATE Expense SET type=%s, amount=%s, expense_date=%s "
                "WHERE expense_id=%s",
                (expense_type, amount, expense_date, expense_id)
            )

        elif action == "delete":
            expense_id = request.form["expense_id"]
            cursor.execute(
                "DELETE FROM Expense WHERE expense_id=%s",
                (expense_id,)
            )

        connection.commit()
        cursor.close()
        connection.close()
        return redirect(url_for("expenses"))

    cursor.execute(
        "SELECT * FROM Expense ORDER BY expense_date DESC, expense_id DESC"
    )
    expense_list = cursor.fetchall()

    cursor.execute("SELECT COALESCE(SUM(amount), 0) AS total FROM Expense")
    total_expenses = cursor.fetchone()["total"]

    cursor.close()
    connection.close()

    return render_template(
        "expenses.html",
        expenses=expense_list,
        total_expenses=total_expenses
    )


@app.route("/profit")
@login_required
def profit():
    period = request.args.get("period", "daily").lower()

    if period not in ("daily", "weekly", "monthly"):
        period = "daily"

    today = date.today()

    if period == "daily":
        start_date = today
        end_date = today + timedelta(days=1)
        period_label = "Today"

    elif period == "weekly":
        start_date = today - timedelta(days=today.weekday())
        end_date = start_date + timedelta(days=7)
        period_label = "This Week"

    else:
        start_date = today.replace(day=1)

        if today.month == 12:
            end_date = date(today.year + 1, 1, 1)
        else:
            end_date = date(today.year, today.month + 1, 1)

        period_label = "This Month"

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute(
        """
        SELECT COALESCE(SUM(total_amount), 0) AS total_sales
        FROM Bill
        WHERE bill_date >= %s AND bill_date < %s
        """,
        (start_date, end_date)
    )
    sales_row = cursor.fetchone()
    total_sales = sales_row["total_sales"]

    cursor.execute(
        """
        SELECT COALESCE(SUM(amount), 0) AS total_expenses
        FROM Expense
        WHERE expense_date >= %s AND expense_date < %s
        """,
        (start_date, end_date)
    )
    expenses_row = cursor.fetchone()
    total_expenses = expenses_row["total_expenses"]

    cursor.close()
    connection.close()

    net_profit = total_sales - total_expenses

    return render_template(
        "profit.html",
        period=period,
        period_label=period_label,
        total_sales=total_sales,
        total_expenses=total_expenses,
        net_profit=net_profit
    )

@app.route("/reports", methods=["GET"])
@login_required
def reports():
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    query = """
        SELECT b.bill_id, b.customer_id, b.bill_date, b.total_amount,
               p.name AS product_name, d.quantity
        FROM Bill b
        JOIN Bill_Details d ON d.bill_id = b.bill_id
        JOIN Product p ON p.product_id = d.product_id
        WHERE 1 = 1
    """
    params = []

    if start_date:
        query += " AND DATE(b.bill_date) >= %s"
        params.append(start_date)

    if end_date:
        query += " AND DATE(b.bill_date) <= %s"
        params.append(end_date)

    query += " ORDER BY b.bill_date DESC"
    cursor.execute(query, params)
    bills = cursor.fetchall()

    sales_query = """
        SELECT COALESCE(SUM(total_amount), 0) AS total_sales
        FROM Bill
        WHERE 1 = 1
    """
    sales_params = []

    if start_date:
        sales_query += " AND DATE(bill_date) >= %s"
        sales_params.append(start_date)

    if end_date:
        sales_query += " AND DATE(bill_date) <= %s"
        sales_params.append(end_date)

    cursor.execute(sales_query, sales_params)
    total_sales = cursor.fetchone()["total_sales"]

    expense_query = """
        SELECT COALESCE(SUM(amount), 0) AS total_expenses
        FROM Expense
        WHERE 1 = 1
    """
    expense_params = []

    if start_date:
        expense_query += " AND DATE(expense_date) >= %s"
        expense_params.append(start_date)

    if end_date:
        expense_query += " AND DATE(expense_date) <= %s"
        expense_params.append(end_date)

    cursor.execute(expense_query, expense_params)
    total_expenses = cursor.fetchone()["total_expenses"]

    cursor.close()
    connection.close()

    return render_template(
        "reports.html",
        bills=bills,
        total_sales=total_sales,
        total_expenses=total_expenses,
        start_date=start_date,
        end_date=end_date
    )
                    
@app.route("/credit", methods=["GET", "POST"])
@login_required
def credit():
    message = ""

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    if request.method == "POST":
        try:
            customer_id = int(request.form.get("customer_id", ""))
            amount_paid = Decimal(request.form.get("amount_paid", "0"))
            payment_mode = request.form.get("payment_mode", "").strip()

            if amount_paid <= 0:
                message = "Enter an amount greater than zero."
            elif payment_mode not in ("Cash", "UPI", "Card"):
                message = "Choose Cash, UPI, or Card."
            else:
                connection.start_transaction()

                # Lock this customer's unpaid credit rows while recording payment.
                cursor.execute(
                    """
                    SELECT credit_id, pending_amount
                    FROM Credit
                    WHERE customer_id = %s
                      AND pending_amount > 0
                    ORDER BY credit_id
                    FOR UPDATE
                    """,
                    (customer_id,)
                )
                credit_rows = cursor.fetchall()

                total_due = sum(
                    (row["pending_amount"] or Decimal("0.00"))
                    for row in credit_rows
                )

                if not credit_rows:
                    connection.rollback()
                    message = "This customer has no pending credit."
                elif amount_paid > total_due:
                    connection.rollback()
                    message = (
                        "The payment is greater than the customer's pending due "
                        f"of ₹{total_due:.2f}."
                    )
                else:
                    remaining_payment = amount_paid

                    # Apply the payment to credit records, starting with the oldest.
                    for credit_row in credit_rows:
                        if remaining_payment <= 0:
                            break

                        row_due = credit_row["pending_amount"] or Decimal("0.00")
                        amount_for_this_credit = min(row_due, remaining_payment)

                        cursor.execute(
                            """
                            INSERT INTO Payment
                                (credit_id, amount_paid, payment_date, mode)
                            VALUES (%s, %s, %s, %s)
                            """,
                            (
                                credit_row["credit_id"],
                                amount_for_this_credit,
                                date.today(),
                                payment_mode
                            )
                        )

                        cursor.execute(
                            """
                            UPDATE Credit
                            SET pending_amount = pending_amount - %s
                            WHERE credit_id = %s
                            """,
                            (amount_for_this_credit, credit_row["credit_id"])
                        )

                        remaining_payment -= amount_for_this_credit

                    connection.commit()
                    message = "Payment recorded successfully."

        except (ValueError, InvalidOperation, TypeError):
            connection.rollback()
            message = "Enter a valid customer and payment amount."
        except Exception as error:
            connection.rollback()
            message = f"Could not record payment: {error}"

    # Show customers and their total pending dues.
    cursor.execute(
        """
        SELECT
            c.customer_id,
            c.name,
            COALESCE(SUM(cr.pending_amount), 0) AS pending_amount
        FROM Customer AS c
        LEFT JOIN Credit AS cr ON cr.customer_id = c.customer_id
        GROUP BY c.customer_id, c.name
        ORDER BY c.customer_id
        """
    )
    customers = cursor.fetchall()

    # Show saved payments with the customer attached to each credit record.
    cursor.execute(
        """
        SELECT
            c.name,
            p.amount_paid,
            p.mode,
            p.payment_date
        FROM Payment AS p
        JOIN Credit AS cr ON cr.credit_id = p.credit_id
        JOIN Customer AS c ON c.customer_id = cr.customer_id
        ORDER BY p.payment_id DESC
        """
    )
    payments = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template(
        "credit.html",
        customers=customers,
        payments=payments,
        message=message
    )

@app.route("/db-status")
@login_required
def db_status():
    connection = get_db_connection()
    connection.close()
    return "Database connected successfully!"


@app.route("/invoice/<int:bill_id>")
@login_required
def invoice(bill_id):
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute("""
        SELECT bill_id, customer_id, bill_date, total_amount
        FROM Bill
        WHERE bill_id = %s
    """, (bill_id,))
    bill = cursor.fetchone()

    if bill is None:
        cursor.close()
        connection.close()
        return "Bill not found", 404

    cursor.execute("""
        SELECT p.name AS product_name, p.price, d.quantity,
               (p.price * d.quantity) AS line_total
        FROM Bill_Details d
        JOIN Product p ON p.product_id = d.product_id
        WHERE d.bill_id = %s
    """, (bill_id,))
    items = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template("invoice.html", bill=bill, items=items)


if __name__ == "__main__":
    app.run(debug=True)