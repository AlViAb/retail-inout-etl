-- ============================================================================
-- SISTEMA IN/OUT RETAIL DE ROPA — ESQUEMA RELACIONAL Y VISTAS ANALÍTICAS
-- Motor: MySQL (Compatible con MySQL 5.7 y 8.0+)
-- ============================================================================

CREATE DATABASE IF NOT EXISTS retail_inout_db
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE retail_inout_db;

-- ----------------------------------------------------------------------------
-- 1. TABLAS OPERATIVAS Y DE GOBERNANZA
-- ----------------------------------------------------------------------------

-- Catálogo único de Clientes
CREATE TABLE IF NOT EXISTS clientes (
    id_cliente VARCHAR(20) PRIMARY KEY,
    nombre VARCHAR(120) NOT NULL,
    telefono VARCHAR(15) NOT NULL,
    canal_contacto VARCHAR(40),
    notas_talla VARCHAR(150),
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

-- Pedidos (Single Source of Truth de ventas, saldos y estatus)
CREATE TABLE IF NOT EXISTS pedidos (
    id_pedido VARCHAR(20) PRIMARY KEY,
    fecha_pedido DATE NOT NULL,
    id_cliente VARCHAR(20) NOT NULL,
    producto VARCHAR(150) NOT NULL,
    talla_color VARCHAR(60),
    cantidad INT NOT NULL CHECK (cantidad > 0),
    precio_compra_unit DECIMAL(10,2) NOT NULL CHECK (precio_compra_unit >= 0),
    precio_venta_unit DECIMAL(10,2) NOT NULL CHECK (precio_venta_unit >= 0),
    total_venta DECIMAL(10,2) NOT NULL,
    total_abonado DECIMAL(10,2) NOT NULL DEFAULT 0.00,
    saldo_pendiente DECIMAL(10,2) NOT NULL,
    estado_pago ENUM('Pendiente', 'Parcial', 'Pagado') NOT NULL DEFAULT 'Pendiente',
    estado_entrega ENUM('Pendiente', 'En Camino', 'Entregado', 'Cancelado') NOT NULL DEFAULT 'Pendiente',
    utilidad_estimada DECIMAL(10,2) NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_pedidos_cliente FOREIGN KEY (id_cliente)
        REFERENCES clientes(id_cliente) ON UPDATE CASCADE
);

-- Entradas reales de dinero (IN — Anticipos y liquidaciones)
CREATE TABLE IF NOT EXISTS abonos (
    id_abono VARCHAR(20) PRIMARY KEY,
    fecha_abono DATE NOT NULL,
    id_pedido VARCHAR(20) NOT NULL,
    monto_abonado DECIMAL(10,2) NOT NULL CHECK (monto_abonado > 0),
    metodo_pago VARCHAR(40) NOT NULL,
    notas VARCHAR(255),
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_abonos_pedido FOREIGN KEY (id_pedido)
        REFERENCES pedidos(id_pedido) ON UPDATE CASCADE
);

-- Salidas de dinero e inyecciones de capital (OUT / IN Capital)
CREATE TABLE IF NOT EXISTS gastos_movimientos (
    id_movimiento VARCHAR(20) PRIMARY KEY,
    fecha DATE NOT NULL,
    tipo_flujo VARCHAR(40) NOT NULL,
    categoria VARCHAR(60) NOT NULL,
    concepto VARCHAR(200) NOT NULL,
    monto DECIMAL(10,2) NOT NULL CHECK (monto > 0),
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

-- Bitácora de Auditoría ETL (Trazabilidad de ejecuciones)
CREATE TABLE IF NOT EXISTS etl_audit_logs (
    run_id INT AUTO_INCREMENT PRIMARY KEY,
    executed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    source_file VARCHAR(150) NOT NULL,
    clientes_upserted INT NOT NULL DEFAULT 0,
    pedidos_upserted INT NOT NULL DEFAULT 0,
    abonos_upserted INT NOT NULL DEFAULT 0,
    gastos_upserted INT NOT NULL DEFAULT 0,
    quarantine_count INT NOT NULL DEFAULT 0,
    status VARCHAR(25) NOT NULL
);

-- ----------------------------------------------------------------------------
-- 2. VISTAS ANALÍTICAS (Capa de consumo para BI / Streamlit)
-- ----------------------------------------------------------------------------

-- Vista 1: Resumen Ejecutivo de Caja Real vs. Cartera
CREATE OR REPLACE VIEW vw_resumen_caja AS
SELECT
    COALESCE((SELECT SUM(monto_abonado) FROM abonos), 0)
    + COALESCE((SELECT SUM(monto) FROM gastos_movimientos WHERE tipo_flujo = 'Entrada (Capital)'), 0)
    - COALESCE((SELECT SUM(monto) FROM gastos_movimientos WHERE tipo_flujo LIKE 'Salida%'), 0) AS dinero_real_en_caja,
    COALESCE((SELECT SUM(saldo_pendiente) FROM pedidos WHERE estado_entrega <> 'Cancelado'), 0) AS cartera_por_cobrar,
    COALESCE((SELECT SUM(total_venta) FROM pedidos WHERE estado_entrega <> 'Cancelado'), 0) AS total_vendido_historico,
    COALESCE((SELECT SUM(utilidad_estimada) FROM pedidos WHERE estado_entrega <> 'Cancelado'), 0) AS utilidad_bruta_estimada;

-- Vista 2: Cuentas por Cobrar con antigüedad de deuda
CREATE OR REPLACE VIEW vw_cartera_cobranza AS
SELECT
    p.id_pedido,
    p.fecha_pedido,
    DATEDIFF(CURDATE(), p.fecha_pedido) AS dias_transcurridos,
    c.nombre AS cliente,
    c.telefono,
    c.canal_contacto,
    p.producto,
    p.talla_color,
    p.total_venta,
    p.total_abonado,
    p.saldo_pendiente,
    p.estado_pago,
    p.estado_entrega
FROM pedidos p
JOIN clientes c ON p.id_cliente = c.id_cliente
WHERE p.saldo_pendiente > 0
  AND p.estado_entrega <> 'Cancelado'
ORDER BY dias_transcurridos DESC, p.saldo_pendiente DESC;

-- Vista 3A: Unificación de entradas (abonos) y movimientos de caja
CREATE OR REPLACE VIEW vw_movimientos_unificados AS
SELECT 
    DATE_FORMAT(fecha_abono, '%Y-%m') AS mes, 
    monto_abonado AS entrada, 
    0 AS salida
FROM abonos
UNION ALL
SELECT 
    DATE_FORMAT(fecha, '%Y-%m') AS mes,
    CASE WHEN tipo_flujo = 'Entrada (Capital)' THEN monto ELSE 0 END AS entrada,
    CASE WHEN tipo_flujo LIKE 'Salida%' THEN monto ELSE 0 END AS salida
FROM gastos_movimientos;

-- Vista 3B: Flujo de Efectivo Mensual agrupado
CREATE OR REPLACE VIEW vw_flujo_mensual AS
SELECT
    mes,
    SUM(entrada) AS total_entradas,
    SUM(salida) AS total_salidas,
    SUM(entrada - salida) AS flujo_neto_mes
FROM vw_movimientos_unificados
GROUP BY mes
ORDER BY mes DESC;

-- Vista 4: Rentabilidad y Margen por Prenda
CREATE OR REPLACE VIEW vw_rentabilidad_prendas AS
SELECT
    producto,
    SUM(cantidad) AS unidades_vendidas,
    SUM(total_venta) AS ingresos_totales,
    SUM(cantidad * precio_compra_unit) AS costo_mercancia,
    SUM(utilidad_estimada) AS utilidad_bruta,
    ROUND((SUM(utilidad_estimada) / NULLIF(SUM(total_venta), 0)) * 100, 2) AS margen_porcentaje
FROM pedidos
WHERE estado_entrega <> 'Cancelado'
GROUP BY producto
ORDER BY utilidad_bruta DESC;