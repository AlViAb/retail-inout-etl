import os
import re
from datetime import datetime
import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from dotenv import load_dotenv

load_dotenv()

EXCEL_PATH = os.getenv("EXCEL_PATH", "data/Retail_InOut_v1.xlsx")
QUARANTINE_PATH = "logs/quarantine_errors.csv"

DB_USER = os.getenv("MYSQL_USER", "root")
DB_PASS = os.getenv("MYSQL_PASSWORD", "")
DB_HOST = os.getenv("MYSQL_HOST", "localhost")
DB_PORT = os.getenv("MYSQL_PORT", "3306")
DB_NAME = os.getenv("MYSQL_DB", "retail_inout_db")

DATABASE_URL = URL.create(
    drivername="mysql+pymysql",
    username=DB_USER,
    password=DB_PASS,
    host=DB_HOST,
    port=int(DB_PORT),
    database=DB_NAME,
)

def clean_str(val):
    if pd.isna(val):
        return None
    cleaned = str(val).strip()
    return cleaned if cleaned != "" else None


def normalize_phone(val):
    if pd.isna(val):
        return None
    digits = re.sub(r"\D", "", str(val))
    return digits[-10:] if len(digits) >= 10 else None


def extract_client_id(display_val):
    """Convierte 'CLI-001 - María Fernanda López' en 'CLI-001'."""
    cleaned = clean_str(display_val)
    if not cleaned:
        return None
    return cleaned.split(" - ")[0].strip()


def run_etl():
    os.makedirs("logs", exist_ok=True)
    quarantine_records = []

    # 1. EXTRACT
    xls = pd.ExcelFile(EXCEL_PATH, engine="openpyxl")
    df_clientes_raw = pd.read_excel(xls, sheet_name="1_Clientes")
    df_pedidos_raw = pd.read_excel(xls, sheet_name="2_Pedidos")
    df_abonos_raw = pd.read_excel(xls, sheet_name="3_Abonos")
    df_gastos_raw = pd.read_excel(xls, sheet_name="4_Gastos_Movimientos")

    # 2. TRANSFORM & DATA QUALITY — CLIENTES
    df_clientes_raw = df_clientes_raw.dropna(subset=["id_cliente"]).copy()
    valid_clientes = []
    for _, row in df_clientes_raw.iterrows():
        cid = clean_str(row.get("id_cliente"))
        nombre = clean_str(row.get("nombre"))
        tel = normalize_phone(row.get("telefono"))

        if not cid or not nombre or not tel:
            quarantine_records.append({
                "tabla": "1_Clientes",
                "id_registro": cid,
                "motivo": "Falta id_cliente, nombre o teléfono válido de 10 dígitos"
            })
            continue

        valid_clientes.append({
            "id_cliente": cid,
            "nombre": nombre,
            "telefono": tel,
            "canal_contacto": clean_str(row.get("canal_contacto")) or "Otro",
            "notas_talla": clean_str(row.get("notas_talla"))
        })

    df_clientes = pd.DataFrame(valid_clientes).drop_duplicates(subset=["id_cliente"], keep="last")
    valid_client_ids = set(df_clientes["id_cliente"]) if not df_clientes.empty else set()

    # 3. TRANSFORM & DATA QUALITY — PEDIDOS
    df_pedidos_raw = df_pedidos_raw.dropna(subset=["id_pedido"]).copy()
    valid_pedidos = []
    for _, row in df_pedidos_raw.iterrows():
        pid = clean_str(row.get("id_pedido"))
        cid = extract_client_id(row.get("cliente_display"))
        producto = clean_str(row.get("producto"))
        fecha = pd.to_datetime(row.get("fecha_pedido"), errors="coerce")

        try:
            cantidad = int(row.get("cantidad", 0))
            p_compra = float(row.get("precio_compra_unit", 0))
            p_venta = float(row.get("precio_venta_unit", 0))
        except (ValueError, TypeError):
            cantidad, p_compra, p_venta = 0, -1, -1

        if not pid or pd.isna(fecha) or not producto or cantidad <= 0 or p_compra < 0 or p_venta < 0:
            quarantine_records.append({
                "tabla": "2_Pedidos",
                "id_registro": pid,
                "motivo": "Campos obligatorios incompletos, fecha inválida o precios/cantidad negativos"
            })
            continue

        if cid not in valid_client_ids:
            quarantine_records.append({
                "tabla": "2_Pedidos",
                "id_registro": pid,
                "motivo": f"Cliente '{cid}' no existe en 1_Clientes"
            })
            continue

        valid_pedidos.append({
            "id_pedido": pid,
            "fecha_pedido": fecha.date(),
            "id_cliente": cid,
            "producto": producto,
            "talla_color": clean_str(row.get("talla_color")),
            "cantidad": cantidad,
            "precio_compra_unit": round(p_compra, 2),
            "precio_venta_unit": round(p_venta, 2),
            "estado_entrega": clean_str(row.get("estado_entrega")) or "Pendiente"
        })

    df_pedidos = pd.DataFrame(valid_pedidos).drop_duplicates(subset=["id_pedido"], keep="last")
    valid_pedido_ids = set(df_pedidos["id_pedido"]) if not df_pedidos.empty else set()

    # 4. TRANSFORM & DATA QUALITY — ABONOS
    df_abonos_raw = df_abonos_raw.dropna(subset=["id_abono"]).copy()
    valid_abonos = []
    for _, row in df_abonos_raw.iterrows():
        aid = clean_str(row.get("id_abono"))
        pid = clean_str(row.get("id_pedido"))
        fecha = pd.to_datetime(row.get("fecha_abono"), errors="coerce")
        try:
            monto = float(row.get("monto_abonado", 0))
        except (ValueError, TypeError):
            monto = 0

        if not aid or pd.isna(fecha) or monto <= 0:
            quarantine_records.append({
                "tabla": "3_Abonos",
                "id_registro": aid,
                "motivo": "Fecha inválida o monto abonado <= 0"
            })
            continue

        if pid not in valid_pedido_ids:
            quarantine_records.append({
                "tabla": "3_Abonos",
                "id_registro": aid,
                "motivo": f"Pedido huérfano: '{pid}' no existe en 2_Pedidos"
            })
            continue

        valid_abonos.append({
            "id_abono": aid,
            "fecha_abono": fecha.date(),
            "id_pedido": pid,
            "monto_abonado": round(monto, 2),
            "metodo_pago": clean_str(row.get("metodo_pago")) or "Efectivo",
            "notas": clean_str(row.get("notas"))
        })

    df_abonos = pd.DataFrame(valid_abonos).drop_duplicates(subset=["id_abono"], keep="last")

    # Recálculo determinista de estados de pago en Pedidos (Single Source of Truth)
    if not df_pedidos.empty:
        abonos_por_pedido = (
            df_abonos.groupby("id_pedido")["monto_abonado"].sum().to_dict()
            if not df_abonos.empty else {}
        )
        df_pedidos["total_venta"] = (df_pedidos["cantidad"] * df_pedidos["precio_venta_unit"]).round(2)
        df_pedidos["total_abonado"] = df_pedidos["id_pedido"].map(abonos_por_pedido).fillna(0.0).round(2)
        df_pedidos["saldo_pendiente"] = (df_pedidos["total_venta"] - df_pedidos["total_abonado"]).round(2)
        df_pedidos["utilidad_estimada"] = (
            df_pedidos["total_venta"] - (df_pedidos["cantidad"] * df_pedidos["precio_compra_unit"])
        ).round(2)

        def calc_estado_pago(r):
            if r["total_abonado"] <= 0:
                return "Pendiente"
            elif r["total_abonado"] < r["total_venta"]:
                return "Parcial"
            return "Pagado"

        df_pedidos["estado_pago"] = df_pedidos.apply(calc_estado_pago, axis=1)

    # 5. TRANSFORM & DATA QUALITY — GASTOS Y MOVIMIENTOS
    df_gastos_raw = df_gastos_raw.dropna(subset=["id_movimiento"]).copy()
    valid_gastos = []
    for _, row in df_gastos_raw.iterrows():
        mid = clean_str(row.get("id_movimiento"))
        fecha = pd.to_datetime(row.get("fecha"), errors="coerce")
        tipo = clean_str(row.get("tipo_flujo"))
        cat = clean_str(row.get("categoria"))
        conc = clean_str(row.get("concepto"))
        try:
            monto = float(row.get("monto", 0))
        except (ValueError, TypeError):
            monto = 0

        if not mid or pd.isna(fecha) or not tipo or not conc or monto <= 0:
            quarantine_records.append({
                "tabla": "4_Gastos_Movimientos",
                "id_registro": mid,
                "motivo": "Campos faltantes o monto <= 0"
            })
            continue

        valid_gastos.append({
            "id_movimiento": mid,
            "fecha": fecha.date(),
            "tipo_flujo": tipo,
            "categoria": cat or "Otro",
            "concepto": conc,
            "monto": round(monto, 2)
        })

    df_gastos = pd.DataFrame(valid_gastos).drop_duplicates(subset=["id_movimiento"], keep="last")

    # Exportar cuarentena si hubo registros rechazados
    if quarantine_records:
        pd.DataFrame(quarantine_records).to_csv(QUARANTINE_PATH, index=False, encoding="utf-8-sig")
    elif os.path.exists(QUARANTINE_PATH):
        os.remove(QUARANTINE_PATH)

    # 6. LOAD IDEMPOTENTE (UPSERT EN TRANSACCIÓN ATÓMICA)
    engine = create_engine(DATABASE_URL)

    upsert_clientes = text("""
        INSERT INTO clientes (id_cliente, nombre, telefono, canal_contacto, notas_talla)
        VALUES (:id_cliente, :nombre, :telefono, :canal_contacto, :notas_talla)
        ON DUPLICATE KEY UPDATE
            nombre = VALUES(nombre),
            telefono = VALUES(telefono),
            canal_contacto = VALUES(canal_contacto),
            notas_talla = VALUES(notas_talla)
    """)

    upsert_pedidos = text("""
        INSERT INTO pedidos (
            id_pedido, fecha_pedido, id_cliente, producto, talla_color,
            cantidad, precio_compra_unit, precio_venta_unit, total_venta,
            total_abonado, saldo_pendiente, estado_pago, estado_entrega, utilidad_estimada
        )
        VALUES (
            :id_pedido, :fecha_pedido, :id_cliente, :producto, :talla_color,
            :cantidad, :precio_compra_unit, :precio_venta_unit, :total_venta,
            :total_abonado, :saldo_pendiente, :estado_pago, :estado_entrega, :utilidad_estimada
        )
        ON DUPLICATE KEY UPDATE
            fecha_pedido = VALUES(fecha_pedido),
            id_cliente = VALUES(id_cliente),
            producto = VALUES(producto),
            talla_color = VALUES(talla_color),
            cantidad = VALUES(cantidad),
            precio_compra_unit = VALUES(precio_compra_unit),
            precio_venta_unit = VALUES(precio_venta_unit),
            total_venta = VALUES(total_venta),
            total_abonado = VALUES(total_abonado),
            saldo_pendiente = VALUES(saldo_pendiente),
            estado_pago = VALUES(estado_pago),
            estado_entrega = VALUES(estado_entrega),
            utilidad_estimada = VALUES(utilidad_estimada)
    """)

    upsert_abonos = text("""
        INSERT INTO abonos (id_abono, fecha_abono, id_pedido, monto_abonado, metodo_pago, notas)
        VALUES (:id_abono, :fecha_abono, :id_pedido, :monto_abonado, :metodo_pago, :notas)
        ON DUPLICATE KEY UPDATE
            fecha_abono = VALUES(fecha_abono),
            id_pedido = VALUES(id_pedido),
            monto_abonado = VALUES(monto_abonado),
            metodo_pago = VALUES(metodo_pago),
            notas = VALUES(notas)
    """)

    upsert_gastos = text("""
        INSERT INTO gastos_movimientos (id_movimiento, fecha, tipo_flujo, categoria, concepto, monto)
        VALUES (:id_movimiento, :fecha, :tipo_flujo, :categoria, :concepto, :monto)
        ON DUPLICATE KEY UPDATE
            fecha = VALUES(fecha),
            tipo_flujo = VALUES(tipo_flujo),
            categoria = VALUES(categoria),
            concepto = VALUES(concepto),
            monto = VALUES(monto)
    """)

    insert_audit = text("""
        INSERT INTO etl_audit_logs (
            source_file, clientes_upserted, pedidos_upserted,
            abonos_upserted, gastos_upserted, quarantine_count, status
        )
        VALUES (:source_file, :c, :p, :a, :g, :q, :status)
    """)

    with engine.begin() as conn:
        if not df_clientes.empty:
            conn.execute(upsert_clientes, df_clientes.to_dict(orient="records"))
        if not df_pedidos.empty:
            conn.execute(upsert_pedidos, df_pedidos.to_dict(orient="records"))
        if not df_abonos.empty:
            conn.execute(upsert_abonos, df_abonos.to_dict(orient="records"))
        if not df_gastos.empty:
            conn.execute(upsert_gastos, df_gastos.to_dict(orient="records"))

        conn.execute(insert_audit, {
            "source_file": os.path.basename(EXCEL_PATH),
            "c": len(df_clientes),
            "p": len(df_pedidos),
            "a": len(df_abonos),
            "g": len(df_gastos),
            "q": len(quarantine_records),
            "status": "SUCCESS_WITH_WARNINGS" if quarantine_records else "SUCCESS"
        })

    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] ETL completado:")
    print(f"  - Clientes: {len(df_clientes)} | Pedidos: {len(df_pedidos)} | Abonos: {len(df_abonos)} | Gastos: {len(df_gastos)}")
    print(f"  - Registros en cuarentena: {len(quarantine_records)}")


if __name__ == "__main__":
    run_etl()