import base64
import io
import os
import urllib.parse
from datetime import date

import firebase_admin
import pandas as pd
import streamlit as st
from firebase_admin import credentials, firestore
from fpdf import FPDF
from PIL import Image

# ---------------------------------------------------------
# 1. INICIALIZACIÓN DE FIREBASE
# ---------------------------------------------------------
if not firebase_admin._apps:
    try:
        if "firebase" in st.secrets:
            cred_dict = dict(st.secrets["firebase"])
            cred = credentials.Certificate(cred_dict)
            firebase_admin.initialize_app(cred)
        elif os.path.exists("firebase_key.json"):
            cred = credentials.Certificate("firebase_key.json")
            firebase_admin.initialize_app(cred)
    except Exception as e:
        print(f"Error al inicializar Firebase: {e}")

db = firestore.client() if firebase_admin._apps else None

# ---------------------------------------------------------
# 2. FUNCIONES CLOUD CON CACHÉ
# ---------------------------------------------------------
@st.cache_data(ttl=15, show_spinner=False)
def cargar_inventario_cloud():
    if not db:
        return []
    docs = db.collection("inventario").stream()
    inv = []
    for doc in docs:
        item = doc.to_dict()
        item["id_doc"] = doc.id
        inv.append(item)
    return inv


@st.cache_data(ttl=15, show_spinner=False)
def cargar_ventas_cloud():
    if not db:
        return []
    docs = db.collection("ventas").stream()
    v_lista = []
    for doc in docs:
        v = doc.to_dict()
        v["id_doc"] = doc.id
        v_lista.append(v)
    return sorted(v_lista, key=lambda x: x.get("id_venta", 0))


@st.cache_data(ttl=15, show_spinner=False)
def cargar_binance_cloud():
    if not db:
        return {"saldo_actual": 0.0, "movimientos": []}
    doc_ref = db.collection("binance").document("fondos")
    doc = doc_ref.get()
    if doc.exists:
        return doc.to_dict()
    datos_iniciales = {"saldo_actual": 0.0, "movimientos": []}
    doc_ref.set(datos_iniciales)
    return datos_iniciales


def limpiar_cache_cloud():
    cargar_inventario_cloud.clear()
    cargar_ventas_cloud.clear()
    cargar_binance_cloud.clear()


def guardar_venta_cloud(venta_reg):
    if db:
        db.collection("ventas").add(venta_reg)
        limpiar_cache_cloud()


def actualizar_venta_cloud(id_doc, venta_reg):
    if db and id_doc:
        data_limpia = {k: v for k, v in venta_reg.items() if k != "id_doc"}
        db.collection("ventas").document(id_doc).set(data_limpia)
        limpiar_cache_cloud()


def eliminar_venta_cloud(id_doc):
    if db and id_doc:
        db.collection("ventas").document(id_doc).delete()
        limpiar_cache_cloud()


def guardar_binance_cloud(datos):
    if db:
        db.collection("binance").document("fondos").set(datos)
        limpiar_cache_cloud()


# ---------------------------------------------------------
# 3. GENERADOR DE PDF (FPDF2 EN MEMORIA)
# ---------------------------------------------------------
def _texto_pdf(val) -> str:
    txt = str(val if val is not None else "")
    return txt.encode("latin-1", errors="replace").decode("latin-1")


def generar_factura_pdf_bytes(venta_reg: dict) -> bytes:
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(0, 10, _texto_pdf("LUIS STORE"), ln=True)

    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 5, _texto_pdf("Tienda Online | Cabimas, Zulia | Tel: 0412-4543304"), ln=True)
    pdf.ln(4)

    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(
        0,
        6,
        _texto_pdf(
            f"Factura N.: #{venta_reg.get('id_venta', '')}   |   Fecha: {venta_reg.get('fecha_entrega', '')}"
        ),
        ln=True,
    )
    pdf.set_font("Helvetica", "", 11)
    pdf.cell(0, 6, _texto_pdf(f"Cliente: {venta_reg.get('cliente', 'Cliente General')}"), ln=True)
    if venta_reg.get("telefono"):
        pdf.cell(0, 6, _texto_pdf(f"Telefono: {venta_reg.get('telefono')}"), ln=True)
    pdf.cell(0, 6, _texto_pdf(f"Condicion: {venta_reg.get('estado', '')}"), ln=True)
    pdf.ln(5)

    # Cabecera tabla
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(18, 8, "Cant", border=1)
    pdf.cell(102, 8, "Descripcion", border=1)
    pdf.cell(35, 8, "P. Unit BCV", border=1, align="R")
    pdf.cell(35, 8, "Subtotal", border=1, align="R", ln=True)

    pdf.set_font("Helvetica", "", 10)
    items = venta_reg.get("items_carrito") or []
    if items:
        for itm in items:
            cant = int(itm.get("cantidad", 1))
            desc = f"{itm.get('nombre', '')} (Talla: {itm.get('talla', '')})"
            p_unit = float(itm.get("precio_bcv", 0.0))
            sub = p_unit * cant
            pdf.cell(18, 8, str(cant), border=1)
            pdf.cell(102, 8, _texto_pdf(desc[:54]), border=1)
            pdf.cell(35, 8, f"${p_unit:.2f}", border=1, align="R")
            pdf.cell(35, 8, f"${sub:.2f}", border=1, align="R", ln=True)
    else:
        cant = int(venta_reg.get("cantidad", 1))
        desc = str(venta_reg.get("producto", "Venta"))
        total_bcv = float(venta_reg.get("total_venta_bcv", 0.0))
        p_unit = total_bcv / max(1, cant)
        pdf.cell(18, 8, str(cant), border=1)
        pdf.cell(102, 8, _texto_pdf(desc[:54]), border=1)
        pdf.cell(35, 8, f"${p_unit:.2f}", border=1, align="R")
        pdf.cell(35, 8, f"${total_bcv:.2f}", border=1, align="R", ln=True)

    pdf.ln(5)
    pdf.set_font("Helvetica", "B", 13)
    total_bcv = float(venta_reg.get("total_venta_bcv", 0.0))
    total_usdt = float(venta_reg.get("total_venta_usdt", 0.0))
    pdf.cell(0, 9, _texto_pdf(f"TOTAL A PAGAR: ${total_bcv:.2f} BCV"), ln=True, align="R")

    pdf.set_font("Helvetica", "", 9)
    pdf.cell(0, 5, _texto_pdf(f"Ref. interna: ${total_usdt:.2f} USDT"), ln=True, align="R")
    pdf.ln(6)
    pdf.cell(0, 5, _texto_pdf("Instagram: @luisstore.ve | TikTok: @luisstorecabimas"), ln=True, align="C")

    out = pdf.output()
    return bytes(out) if isinstance(out, (bytearray, memoryview)) else out


def render_factura_html(venta_reg: dict):
    total_bcv = float(venta_reg.get("total_venta_bcv", 0.0))
    items = venta_reg.get("items_carrito") or []
    filas = ""
    if items:
        for itm in items:
            cant = itm.get("cantidad", 1)
            p_unit = float(itm.get("precio_bcv", 0.0))
            sub = p_unit * cant
            filas += (
                f"<tr><td>{cant}</td>"
                f"<td>{itm.get('nombre', '')} (Talla: {itm.get('talla', '')})</td>"
                f"<td>${p_unit:.2f}</td><td><b>${sub:.2f}</b></td></tr>"
            )
    else:
        filas = (
            f"<tr><td>{venta_reg.get('cantidad', 1)}</td>"
            f"<td>{venta_reg.get('producto', '')}</td>"
            f"<td>-</td><td><b>${total_bcv:.2f}</b></td></tr>"
        )

    factura_html = (
        '<div class="invoice-card">'
        '<div class="invoice-header">'
        "<div>"
        '<h2 style="margin:0; color:#b89728; font-size:22px; font-weight:bold; letter-spacing:1px;">LUIS STORE</h2>'
        '<p style="margin:5px 0 0 0; font-size:12px; color:#555555;">Tienda Online | Cabimas, Zulia<br>Tel: 0412-4543304</p>'
        "</div>"
        '<div style="text-align: right;">'
        '<h3 style="margin:0; color:#222222; font-size:15px; letter-spacing:1px;">FACTURA</h3>'
        f'<p style="margin:5px 0 0 0; font-size:12px; color:#555555;">N°: #{venta_reg.get("id_venta", "")}<br>Fecha: {venta_reg.get("fecha_entrega", "")}</p>'
        "</div>"
        "</div>"
        f'<p style="margin-bottom:15px; font-size:13px; color:#222222;"><b>Cliente:</b> {venta_reg.get("cliente", "Cliente General")}</p>'
        '<table class="invoice-table">'
        "<tr><th>Cant</th><th>Descripción</th><th>Precio Unit.</th><th>Total</th></tr>"
        f"{filas}"
        "</table>"
        '<div style="text-align: right; margin-top:15px;">'
        f'<p style="margin:4px 0; font-size:13px; color:#555555;"><b>Condición:</b> {venta_reg.get("estado", "")}</p>'
        f'<h2 style="color:#b89728; margin:8px 0; font-size:20px;">TOTAL: ${total_bcv:.2f} a BCV</h2>'
        "</div>"
        '<hr style="border:0; border-top:1px solid #dddddd; margin:20px 0;">'
        '<div style="text-align: center; font-size: 11px; color: #666666; letter-spacing:0.5px;">'
        "Instagram: @luisstore.ve | TikTok: @luisstorecabimas<br>"
        "<b>¡Gracias por tu compra en Luis Store!</b>"
        "</div>"
        "</div>"
    )
    st.markdown(factura_html, unsafe_allow_html=True)


# ---------------------------------------------------------
# 4. CARGA INICIAL Y ESTADO
# ---------------------------------------------------------
inventario = cargar_inventario_cloud()
ventas = cargar_ventas_cloud()
binance_data = cargar_binance_cloud()

for v in ventas:
    v.setdefault("telefono", "")
    v.setdefault("cliente", "Cliente General")
    v.setdefault("total_venta_bcv", v.get("total_venta_usdt", 0.0))

if "carrito_ventas" not in st.session_state:
    st.session_state.carrito_ventas = []
if "ultima_factura" not in st.session_state:
    st.session_state.ultima_factura = None

st.set_page_config(page_title="LUIS STORE | Control & Ventas Cloud", layout="wide")

st.markdown(
    """
    <style>
        .invoice-card {
            background: #ffffff;
            color: #111111;
            padding: 35px;
            border-radius: 14px;
            border: 1px solid #d4af37;
            font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif;
            max-width: 520px;
            margin: auto;
            box-shadow: 0 8px 25px rgba(0,0,0,0.1);
        }
        .invoice-header {
            display: flex;
            justify-content: space-between;
            border-bottom: 2px solid #d4af37;
            padding-bottom: 15px;
            margin-bottom: 20px;
        }
        .invoice-table {
            width: 100%;
            border-collapse: collapse;
            margin-top: 15px;
            margin-bottom: 20px;
        }
        .invoice-table th {
            background-color: #f9f9f9;
            color: #b89728;
            padding: 10px;
            text-align: left;
            font-size: 13px;
            border-bottom: 1px solid #ddd;
        }
        .invoice-table td {
            padding: 10px;
            border-bottom: 1px solid #eee;
            font-size: 13px;
            color: #222222;
        }
    </style>
    """,
    unsafe_allow_html=True,
)

if not db:
    st.error("⚠️ No se encontró la conexión con Firebase. Configura tus Secrets en Streamlit Cloud.")

with st.sidebar:
    st.markdown("## 🔥 LUIS STORE (Cloud)")
    st.markdown("---")
    menu = st.selectbox(
        "Menú Principal",
        [
            "🛒 Registrar Venta",
            "📦 Módulo de Inventario (Tallas y Stock)",
            "➕ Agregar Nuevo Producto / Talla",
            "✏️ Editar / Eliminar / Fotos (Inventario)",
            "📋 Cuentas por Cobrar (Cuotas)",
            "🟡 Fondos Disponibles en Binance",
            "📊 Historial, Facturación & Finanzas",
        ],
    )
    if st.button("🔄 Sincronizar Nube"):
        limpiar_cache_cloud()
        st.rerun()

st.title("🔥 LUIS STORE — Control Cloud & Ventas")
st.markdown("Administra tus prendas, tallas, stock, precios a $ a BCV, Binance y descarga facturas en PDF.")

# ---------------------------------------------------------
# 1. REGISTRAR VENTA
# ---------------------------------------------------------
if menu == "🛒 Registrar Venta":
    st.subheader("🛒 Registrar Venta Multiproducto (Carrito Cloud)")

    if not inventario:
        st.warning("⚠️ No hay productos en el inventario de la nube. Ve primero a 'Agregar Nuevo Producto / Talla'.")
    else:
        opciones_prod = [
            f"ID {i}: {p['nombre']} - Talla: {p['talla']} (Stock: {p['stock']} | USDT: ${p['precio_usdt']} | $ BCV: ${p.get('precio_bcv', 0)})"
            for i, p in enumerate(inventario)
        ]
        seleccion = st.selectbox("Selecciona un producto para agregar al carrito:", opciones_prod)
        idx = int(seleccion.split(":")[0].replace("ID", "").strip())
        producto_elegido = inventario[idx]

        if producto_elegido.get("foto_base64"):
            try:
                img_bytes = base64.b64decode(producto_elegido["foto_base64"])
                st.image(img_bytes, width=130, caption=f"{producto_elegido['nombre']} - Talla {producto_elegido['talla']}")
            except Exception:
                pass

        cantidad_a_vender = st.number_input(
            "Cantidad:", min_value=1, max_value=max(1, int(producto_elegido["stock"])), step=1, key="input_cant_carrito"
        )

        if st.button("➕ Agregar al Carrito de Venta"):
            if producto_elegido["stock"] < cantidad_a_vender:
                st.error("❌ Stock insuficiente para agregar esa cantidad.")
            else:
                en_carrito = False
                for item in st.session_state.carrito_ventas:
                    if item["id_doc"] == producto_elegido.get("id_doc"):
                        if (item["cantidad"] + cantidad_a_vender) > producto_elegido["stock"]:
                            st.error("❌ La cantidad total en el carrito supera el stock disponible.")
                        else:
                            item["cantidad"] += cantidad_a_vender
                            st.success(f"✅ Se actualizó la cantidad de {producto_elegido['nombre']} en el carrito.")
                        en_carrito = True
                        break
                if not en_carrito:
                    st.session_state.carrito_ventas.append(
                        {
                            "id_doc": producto_elegido.get("id_doc", ""),
                            "nombre": producto_elegido["nombre"],
                            "talla": producto_elegido["talla"],
                            "cantidad": cantidad_a_vender,
                            "costo_usdt": producto_elegido["costo_usdt"],
                            "envio_usdt": producto_elegido["envio_usdt"],
                            "precio_usdt": producto_elegido["precio_usdt"],
                            "precio_bcv": producto_elegido.get("precio_bcv", 0),
                        }
                    )
                    st.success(f"✅ ¡{producto_elegido['nombre']} agregado al carrito!")

        st.markdown("---")
        st.subheader("📋 Productos en el Carrito Actual")

        if not st.session_state.carrito_ventas:
            st.info("El carrito de compras está vacío.")
        else:
            total_usdt_carrito = 0.0
            total_bcv_carrito = 0.0
            for i, item in enumerate(st.session_state.carrito_ventas):
                sub_usdt = item["precio_usdt"] * item["cantidad"]
                sub_bcv = item["precio_bcv"] * item["cantidad"]
                total_usdt_carrito += sub_usdt
                total_bcv_carrito += sub_bcv
                c1, c2, c3 = st.columns([3, 2, 1])
                c1.write(f"**{item['nombre']}** (Talla: {item['talla']}) x{item['cantidad']}")
                c2.write(f"Subtotal: ${sub_bcv:.2f} a BCV")
                if c3.button("🗑️", key=f"del_cart_{i}"):
                    st.session_state.carrito_ventas.pop(i)
                    st.rerun()

            st.markdown(f"### 💵 **Monto Total a Pagar: ${total_bcv_carrito:.2f} a BCV**")
            st.markdown(f"*(Equivalente interno: ${total_usdt_carrito:.2f} USDT)*")

            cliente = st.text_input("Nombre del Cliente:", value="") or "Cliente General"
            telefono_cliente = st.text_input("Número de Teléfono / WhatsApp:", value="")
            tipo_pago = st.radio("Condición de pago:", ["Contado (Pagado de una vez)", "Venta por Cuotas (Pendiente)"])

            fecha_entrega = str(date.today())
            cuotas = 1
            detalle_cuotas = []

            if "Cuotas" in tipo_pago:
                fecha_entrega = str(st.date_input("Fecha de Entrega:", value=date.today()))
                cuotas = st.selectbox("Número de Cuotas:", list(range(1, 13)))
                monto_por_cuota_usdt = total_usdt_carrito / cuotas
                for c in range(1, cuotas + 1):
                    f_cuota = st.date_input(f"Fecha límite cuota #{c}:", value=date.today(), key=f"cuota_f_{c}")
                    detalle_cuotas.append(
                        {
                            "nro": c,
                            "monto_estimado": monto_por_cuota_usdt,
                            "monto_pagado": 0.0,
                            "monto_pagado_bcv": 0.0,
                            "fecha": str(f_cuota),
                            "pagada": False,
                        }
                    )

            if st.button("Confirmar y Registrar Venta Total"):
                stock_ok = True
                for item in st.session_state.carrito_ventas:
                    prod_inv = next((p for p in inventario if p.get("id_doc") == item["id_doc"]), None)
                    if not prod_inv or prod_inv["stock"] < item["cantidad"]:
                        st.error(f"❌ Stock insuficiente para {item['nombre']} (Talla {item['talla']}).")
                        stock_ok = False
                        break

                if stock_ok:
                    inversion_total = 0.0
                    ganancia_total = 0.0
                    resumen = []
                    for item in st.session_state.carrito_ventas:
                        prod_inv = next((p for p in inventario if p.get("id_doc") == item["id_doc"]), None)
                        if prod_inv:
                            prod_inv["stock"] -= item["cantidad"]
                            db.collection("inventario").document(prod_inv["id_doc"]).update({"stock": prod_inv["stock"]})
                            inv_uni = (prod_inv["costo_usdt"] + prod_inv["envio_usdt"]) * item["cantidad"]
                            inversion_total += inv_uni
                            ganancia_total += (item["precio_usdt"] * item["cantidad"]) - inv_uni
                            resumen.append(f"{item['cantidad']}x {item['nombre']} (Talla {item['talla']})")

                    estado = "CUOTAS (Pendiente)" if "Cuotas" in tipo_pago else "PAGADO"
                    if not detalle_cuotas:
                        detalle_cuotas = [
                            {
                                "nro": 1,
                                "monto_estimado": total_usdt_carrito,
                                "monto_pagado": total_usdt_carrito,
                                "monto_pagado_bcv": total_bcv_carrito,
                                "fecha": fecha_entrega,
                                "pagada": True,
                            }
                        ]
                        binance_data["saldo_actual"] = float(binance_data.get("saldo_actual", 0.0)) + total_usdt_carrito
                        binance_data.setdefault("movimientos", []).append(
                            {
                                "fecha": str(date.today()),
                                "tipo": "Entrada USDT (Venta Contado Carrito Cloud)",
                                "monto": total_usdt_carrito,
                                "descripcion": f"Venta Multiproducto Contado: {', '.join(resumen)}",
                            }
                        )
                        guardar_binance_cloud(binance_data)

                    max_id = max([int(v.get("id_venta", 0)) for v in ventas], default=0)
                    venta_reg = {
                        "id_venta": max_id + 1,
                        "producto": " / ".join(resumen),
                        "talla": "Múltiple",
                        "cantidad": sum(item["cantidad"] for item in st.session_state.carrito_ventas),
                        "total_venta_usdt": total_usdt_carrito,
                        "total_venta_bcv": total_bcv_carrito,
                        "ganancia_usdt": ganancia_total,
                        "reinversion_usdt": inversion_total,
                        "estado": estado,
                        "cliente": cliente.strip() or "Cliente General",
                        "telefono": telefono_cliente.strip(),
                        "fecha_entrega": fecha_entrega,
                        "cuotas": cuotas,
                        "detalle_cuotas": detalle_cuotas,
                        "items_carrito": st.session_state.carrito_ventas.copy(),
                    }

                    guardar_venta_cloud(venta_reg)
                    st.session_state.ultima_factura = venta_reg
                    st.session_state.carrito_ventas = []
                    st.rerun()

    if st.session_state.ultima_factura:
        venta_reg = st.session_state.ultima_factura
        st.markdown("---")
        st.success("✅ ¡Venta registrada en Firebase Cloud!")
        st.markdown("### 🧾 Factura Digital Consolidada")

        col_a, col_b = st.columns(2)
        pdf_bytes = generar_factura_pdf_bytes(venta_reg)
        col_a.download_button(
            label="📄 Descargar Factura en PDF",
            data=io.BytesIO(pdf_bytes),
            file_name=f"factura_luisstore_{venta_reg['id_venta']}.pdf",
            mime="application/pdf",
            key="dl_ultima_factura_pdf",
        )

        tel = venta_reg.get("telefono", "").strip()
        if tel:
            tel_limpio = "".join(filter(str.isdigit, tel))
            if not tel_limpio.startswith("58") and len(tel_limpio) == 10:
                tel_limpio = "58" + tel_limpio
            msg_wa = (
                f"🔥 *LUIS STORE* 🔥\nFactura N° #{venta_reg['id_venta']}\n"
                f"Cliente: {venta_reg['cliente']}\nFecha: {venta_reg['fecha_entrega']}\n"
                f"*TOTAL A PAGAR:* ${float(venta_reg['total_venta_bcv']):.2f} a BCV"
            )
            url_wa = f"https://wa.me/{tel_limpio}?text={urllib.parse.quote(msg_wa)}"
            col_b.markdown(f"[💬 Enviar por WhatsApp al {tel}]({url_wa})")

        render_factura_html(venta_reg)

# ---------------------------------------------------------
# 2. INVENTARIO
# ---------------------------------------------------------
elif menu == "📦 Módulo de Inventario (Tallas y Stock)":
    st.subheader("📦 Inventario General Organizado en la Nube")
    if not inventario:
        st.info("No hay productos registrados en Firebase todavía.")
    else:
        for i, p in enumerate(inventario):
            st.markdown("---")
            c_img, c_info = st.columns([1, 3])
            with c_img:
                if p.get("foto_base64"):
                    try:
                        st.image(base64.b64decode(p["foto_base64"]), width=120)
                    except Exception:
                        st.info("Sin foto")
                else:
                    st.info("Sin foto")
            with c_info:
                st.write(f"**ID:** {i} | **Prenda:** {p['nombre']} (Talla: {p['talla']})")
                st.write(f"**Stock Disponible:** {p['stock']} unidades")
                st.write(f"**Precio oficial ($ a BCV):** ${float(p.get('precio_bcv', 0)):.2f}")

# ---------------------------------------------------------
# 3. AGREGAR NUEVO PRODUCTO
# ---------------------------------------------------------
elif menu == "➕ Agregar Nuevo Producto / Talla":
    st.subheader("➕ Registrar Ropa, Talla, Costos, Precios y Foto en Firebase")
    with st.form("form_producto"):
        nombre = st.text_input("Nombre de la prenda")
        talla = st.selectbox("Talla", ["S", "M", "L", "XL", "XXL", "Única", "30", "32", "34", "36", "38"])
        costo_usdt = st.number_input("Costo interno proveedor (USDT):", min_value=0.0, step=0.5)
        envio_usdt = st.number_input("Costo envío unitario (USDT):", min_value=0.0, step=0.1)
        precio_usdt = st.number_input("Precio referencia (USDT):", min_value=0.0, step=0.5)
        precio_bcv = st.number_input("Precio oficial ($ a BCV):", min_value=0.0, step=0.5)
        stock = st.number_input("Stock inicial:", min_value=0, step=1, value=1)
        foto_subida = st.file_uploader("Foto (Opcional):", type=["jpg", "png", "jpeg"])
        submit = st.form_submit_button("Guardar en Firebase 🚀")

        if submit:
            if not nombre.strip():
                st.error("❌ El nombre del producto no puede estar vacío.")
            elif not db:
                st.error("❌ Sin conexión a Firebase.")
            else:
                foto_b64 = ""
                if foto_subida is not None:
                    try:
                        img = Image.open(foto_subida)
                        img.thumbnail((400, 400))
                        buf = io.BytesIO()
                        img.save(buf, format="JPEG", quality=85)
                        foto_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
                    except Exception:
                        foto_b64 = base64.b64encode(foto_subida.read()).decode("utf-8")

                db.collection("inventario").add(
                    {
                        "nombre": nombre.strip(),
                        "talla": talla,
                        "costo_usdt": costo_usdt,
                        "envio_usdt": envio_usdt,
                        "precio_usdt": precio_usdt,
                        "precio_bcv": precio_bcv,
                        "stock": int(stock),
                        "foto_base64": foto_b64,
                    }
                )
                limpiar_cache_cloud()
                st.success(f"✅ ¡{nombre} (Talla: {talla}) guardado en Firebase!")
                st.rerun()

# ---------------------------------------------------------
# 4. EDITAR / ELIMINAR
# ---------------------------------------------------------
elif menu == "✏️ Editar / Eliminar / Fotos (Inventario)":
    st.subheader("✏️ Modificar Precios, Stock, Foto o Eliminar Producto Cloud")
    if not inventario:
        st.warning("⚠️ No hay productos en el inventario.")
    else:
        opciones_editar = [f"ID {i}: {p['nombre']} - Talla: {p['talla']} (Stock: {p['stock']})" for i, p in enumerate(inventario)]
        seleccion_edit = st.selectbox("Selecciona el producto:", opciones_editar)
        idx_edit = int(seleccion_edit.split(":")[0].replace("ID", "").strip())
        prod_actual = inventario[idx_edit]

        if prod_actual.get("foto_base64"):
            try:
                st.image(base64.b64decode(prod_actual["foto_base64"]), width=150, caption="Foto actual")
            except Exception:
                pass

        with st.form("form_editar"):
            nuevo_nombre = st.text_input("Nombre:", value=prod_actual["nombre"])
            nueva_talla = st.text_input("Talla:", value=prod_actual["talla"])
            nuevo_costo = st.number_input("Costo proveedor (USDT):", min_value=0.0, value=float(prod_actual["costo_usdt"]), step=0.5)
            nuevo_envio = st.number_input("Envío unitario (USDT):", min_value=0.0, value=float(prod_actual["envio_usdt"]), step=0.1)
            nuevo_precio_usdt = st.number_input("Precio ref USDT:", min_value=0.0, value=float(prod_actual["precio_usdt"]), step=0.5)
            nuevo_precio_bcv = st.number_input("Precio oficial ($ BCV):", min_value=0.0, value=float(prod_actual.get("precio_bcv", 0)), step=0.5)
            nuevo_stock = st.number_input("Stock:", min_value=0, value=int(prod_actual["stock"]), step=1)
            nueva_foto = st.file_uploader("Actualizar foto:", type=["jpg", "png", "jpeg"], key="edit_foto_file")
            if st.form_submit_button("Actualizar Producto Cloud"):
                foto_b64_act = prod_actual.get("foto_base64", "")
                if nueva_foto is not None:
                    try:
                        img = Image.open(nueva_foto)
                        img.thumbnail((400, 400))
                        buf = io.BytesIO()
                        img.save(buf, format="JPEG", quality=85)
                        foto_b64_act = base64.b64encode(buf.getvalue()).decode("utf-8")
                    except Exception:
                        foto_b64_act = base64.b64encode(nueva_foto.read()).decode("utf-8")

                if prod_actual.get("id_doc") and db:
                    db.collection("inventario").document(prod_actual["id_doc"]).set(
                        {
                            "nombre": nuevo_nombre.strip(),
                            "talla": nueva_talla.strip(),
                            "costo_usdt": nuevo_costo,
                            "envio_usdt": nuevo_envio,
                            "precio_usdt": nuevo_precio_usdt,
                            "precio_bcv": nuevo_precio_bcv,
                            "stock": int(nuevo_stock),
                            "foto_base64": foto_b64_act,
                        }
                    )
                    limpiar_cache_cloud()
                    st.success("✅ Producto actualizado.")
                    st.rerun()

        st.markdown("---")
        if st.button("🗑️ Eliminar este producto del inventario Cloud", type="primary"):
            if prod_actual.get("id_doc") and db:
                db.collection("inventario").document(prod_actual["id_doc"]).delete()
                limpiar_cache_cloud()
                st.success("✅ Producto eliminado.")
                st.rerun()

# ---------------------------------------------------------
# 5. CUENTAS POR COBRAR
# ---------------------------------------------------------
elif menu == "📋 Cuentas por Cobrar (Cuotas)":
    st.subheader("📋 Cuentas Pendientes por Cobrar (Cloud)")
    pendientes = [
        v
        for v in ventas
        if v.get("estado") == "CUOTAS (Pendiente)"
        and any(not c.get("pagada", False) for c in v.get("detalle_cuotas", []))
    ]
    if not pendientes:
        st.success("🎉 No hay cuentas pendientes por cobrar.")
    else:
        for v in pendientes:
            st.markdown("---")
            c1, c2, c3 = st.columns(3)
            c1.write(f"**Venta:** #{v['id_venta']} | **Cliente:** {v.get('cliente')}")
            c2.write(f"**Total BCV:** ${float(v.get('total_venta_bcv', 0)):.2f}")
            c3.download_button(
                "📄 PDF",
                data=io.BytesIO(generar_factura_pdf_bytes(v)),
                file_name=f"factura_{v['id_venta']}.pdf",
                mime="application/pdf",
                key=f"pdf_cobrar_{v.get('id_doc', v['id_venta'])}",
            )
            for c in v.get("detalle_cuotas", []):
                if not c.get("pagada", False):
                    col_q1, col_q2 = st.columns([4, 1])
                    col_q1.write(f"Cuota #{c['nro']} — Vence: {c['fecha']} — Est. ${float(c.get('monto_estimado', 0)):.2f} USDT")
                    if col_q2.button("Marcar pagada", key=f"pag_{v.get('id_doc')}_{c['nro']}"):
                        c["pagada"] = True
                        c["monto_pagado"] = float(c.get("monto_estimado", 0.0))
                        if all(x.get("pagada", False) for x in v["detalle_cuotas"]):
                            v["estado"] = "PAGADO"
                        actualizar_venta_cloud(v.get("id_doc"), v)
                        st.rerun()

# ---------------------------------------------------------
# 6. BINANCE
# ---------------------------------------------------------
elif menu == "🟡 Fondos Disponibles en Binance":
    st.subheader("🟡 Control de Fondos en Binance (Cloud)")
    saldo_actual = float(binance_data.get("saldo_actual", 0.0))
    st.metric("💰 Saldo Actual en Binance", f"${saldo_actual:,.2f} USDT")

    with st.form("form_ajuste_binance"):
        tipo_mov = st.selectbox("Tipo:", ["Entrada de USDT", "Salida / Retiro"])
        monto_mov = st.number_input("Monto (USDT):", min_value=0.0, value=10.0, step=0.5)
        desc_mov = st.text_input("Descripción:")
        if st.form_submit_button("Guardar en Binance Cloud"):
            if monto_mov <= 0:
                st.error("❌ Ingresa un monto mayor a 0.")
            else:
                es_entrada = "Entrada" in tipo_mov
                binance_data["saldo_actual"] = saldo_actual + (monto_mov if es_entrada else -monto_mov)
                binance_data.setdefault("movimientos", []).append(
                    {
                        "fecha": str(date.today()),
                        "tipo": "Entrada USDT" if es_entrada else "Salida USDT",
                        "monto": monto_mov if es_entrada else -monto_mov,
                        "descripcion": desc_mov.strip() or tipo_mov,
                    }
                )
                guardar_binance_cloud(binance_data)
                st.rerun()

    movs = binance_data.get("movimientos", [])
    if movs:
        st.dataframe(pd.DataFrame(movs))

# ---------------------------------------------------------
# 7. HISTORIAL, FACTURACIÓN & FINANZAS
# ---------------------------------------------------------
elif menu == "📊 Historial, Facturación & Finanzas":
    st.subheader("📊 Historial de Ventas y Descarga de Facturas PDF")
    if not ventas:
        st.info("No hay ventas registradas todavía.")
    else:
        total_bcv = sum(float(v.get("total_venta_bcv", 0.0)) for v in ventas)
        total_gan = sum(float(v.get("ganancia_usdt", 0.0)) for v in ventas)
        m1, m2, m3 = st.columns(3)
        m1.metric("Ventas Registradas", len(ventas))
        m2.metric("Facturación Total BCV", f"${total_bcv:,.2f}")
        m3.metric("Ganancia Ref. USDT", f"${total_gan:,.2f}")

        df_ventas = pd.DataFrame(
            [
                {
                    "ID": v.get("id_venta"),
                    "Fecha": v.get("fecha_entrega"),
                    "Cliente": v.get("cliente"),
                    "Productos": v.get("producto"),
                    "Estado": v.get("estado"),
                    "Total BCV": float(v.get("total_venta_bcv", 0.0)),
                    "Ganancia USDT": float(v.get("ganancia_usdt", 0.0)),
                }
                for v in ventas
            ]
        )
        st.dataframe(df_ventas, use_container_width=True)

        opciones_v = [f"Factura #{v.get('id_venta')} — {v.get('cliente')} (${float(v.get('total_venta_bcv', 0)):.2f} BCV)" for v in ventas]
        sel_v = st.selectbox("Selecciona una factura para ver o descargar en PDF:", opciones_v)
        idx_v = opciones_v.index(sel_v)
        venta_sel = ventas[idx_v]

        col_d1, col_d2 = st.columns(2)
        col_d1.download_button(
            "📄 Descargar PDF de esta Factura",
            data=io.BytesIO(generar_factura_pdf_bytes(venta_sel)),
            file_name=f"factura_luisstore_{venta_sel.get('id_venta')}.pdf",
            mime="application/pdf",
            key="dl_hist_pdf",
        )
        if col_d2.button("🗑️ Eliminar esta venta", type="primary"):
            eliminar_venta_cloud(venta_sel.get("id_doc"))
            st.rerun()

        render_factura_html(venta_sel)
