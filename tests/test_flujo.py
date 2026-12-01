import math
import os
import sys

os.environ["DESPACHO_DB"] = ":memory:"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
from fastapi.testclient import TestClient

from app import motor
from app.estado import Estado
from app.main import app

LAT0, LON0 = 19.3727, -99.1587
KM_LON = 1 / (111.32 * math.cos(math.radians(LAT0)))     # grados de longitud por km


class Reloj:
    def __init__(self):
        self.t = 1_700_000_000.0

    def __call__(self):
        return self.t


def punto(km_este=0.0, km_norte=0.0):
    return LAT0 + km_norte / 111.32, LON0 + km_este * KM_LON


AUTO = {"nombre": "Ana Torres", "placa": "ABC123D", "color": "blanco"}                    # el auto del cliente: ahora es obligatorio al pedir
VEH = {"tipo": "moto", "color": "negro", "placa": "XYZ98", "modelo": "Italika FT150"}       # el vehículo de un repartidor


@pytest.fixture
def est():
    r = Reloj()
    e = Estado(":memory:", reloj=r, semilla=1)
    e.r = r
    return e


def con_todos_los_servicios(est):
    """Hoy solo se ofrecen gasolina, aire y paso de corriente; la grúa y la escalada siguen en el código, apagadas."""
    est.config["servicios_activos"] = list(motor.TIPOS)
    return est


def mec(est, nombre="M", hab=("paso_de_corriente", "cambio_de_llanta"), km=(0, 0), prestador=None):
    if prestador is None:
        prestador = "grua" if "grua" in hab else "repartidor"
    m = est.registrar_repartidor(nombre, list(hab), prestador=prestador)
    lat, lon = punto(*km)
    est.turno(m["id"], True, lat, lon)
    return m


def sol(est, km=(1, 0), tipo="paso_de_corriente", via="calle"):
    lat, lon = punto(*km)
    return est.crear_solicitud("Ana", lat, lon, tipo, via)


def atender(est, m, s, accion="termine", nota=""):
    est.paso_despacho()
    est.responder_oferta(m["id"], s["id"], True)
    est.avanzar(m["id"], "llegue", pin=est.solicitudes[m["solicitud_id"]]["pin"])
    est.avanzar(m["id"], accion, nota)


# ------------------------------------------------------------------ flujo básico
def test_flujo_completo(est):
    m = mec(est)
    s = sol(est)
    assert est.paso_despacho() == [(s["id"], m["id"])]
    assert s["estado"] == "ofertada" and m["estado"] == "ofertado" and s["eta_s"] > 0
    est.responder_oferta(m["id"], s["id"], True)
    assert s["estado"] == "aceptada" and m["estado"] == "ocupado"
    est.r.t += 300
    est.avanzar(m["id"], "llegue", pin=est.solicitudes[m["solicitud_id"]]["pin"])
    assert s["estado"] == "en_sitio" and s["t_llegada"] - s["t_creada"] == 300
    est.avanzar(m["id"], "termine")
    assert s["estado"] == "terminada" and s["resultado"] == "resuelta" and m["estado"] == "libre" and m["servicios"] == 1
    assert (m["lat"], m["lon"]) == (s["lat"], s["lon"])
    est.calificar(s["id"], 5)
    assert s["calificacion"] == 5


def test_habilidad_requerida(est):
    mec(est, hab=("paso_de_corriente",))
    s = sol(est, tipo="grua")
    assert est.paso_despacho() == [] and s["estado"] == "pendiente"
    g = mec(est, "G", hab=("grua",), km=(3, 0))
    assert est.paso_despacho() == [(s["id"], g["id"])]


def test_repartidor_no_puede_tener_habilidades_de_grua(est):
    with pytest.raises(ValueError):
        est.registrar_repartidor("X", ["grua"], prestador="repartidor")
    m = est.registrar_repartidor("Y", ["aire_llantas", "grua"], prestador="repartidor")
    assert m["habilidades"] == ["aire_llantas"]


def test_rechazo_reasigna_a_otro(est):
    m1, m2 = mec(est, "cerca", km=(0.5, 0)), mec(est, "lejos", km=(4, 0))
    s = sol(est)
    est.paso_despacho()
    assert s["repartidor_id"] == m1["id"]
    est.responder_oferta(m1["id"], s["id"], False)
    assert s["estado"] == "pendiente" and m1["id"] in s["excluidos"] and m1["estado"] == "libre"
    est.paso_despacho()
    assert s["repartidor_id"] == m2["id"]


def test_oferta_que_expira_se_vuelve_a_ofrecer_al_mismo_repartidor(est):
    """Antes, dejar pasar 30 s lo excluía para siempre y la petición se quedaba atorada."""
    m = mec(est)
    s = sol(est)
    est.paso_despacho()
    est.r.t += est.config["oferta_s"] + 1
    est.expirar_ofertas()
    assert s["estado"] == "pendiente" and m["estado"] == "libre" and not s["excluidos"]
    assert est.paso_despacho() == [(s["id"], m["id"])]


def test_salir_y_entrar_de_turno_con_oferta_abierta_no_aparta(est):
    m = mec(est)
    s = sol(est)
    est.paso_despacho()
    est.turno(m["id"], False)
    lat, lon = punto(0, 0)
    est.turno(m["id"], True, lat, lon)
    assert s["estado"] == "pendiente" and not s["excluidos"]
    assert est.paso_despacho() == [(s["id"], m["id"])]


def test_rechazo_aparta_por_un_rato_y_luego_se_vuelve_a_ofrecer(est):
    m = mec(est)
    s = sol(est)
    est.paso_despacho()
    est.responder_oferta(m["id"], s["id"], False)
    assert est.paso_despacho() == []                             # recién dijo que no: no se le insiste
    est.r.t += est.config["reoferta_s"] + 1
    assert est.paso_despacho() == [(s["id"], m["id"])]           # pasado el tiempo y sin nadie más, se le vuelve a ofrecer


def test_peticion_que_nadie_atiende_se_cierra_y_no_estorba(est):
    vieja = sol(est, km=(0.2, 0))
    est.r.t += est.config["espera_max_s"] + 1
    nueva = sol(est, km=(0.5, 0))
    m = mec(est)
    est.expirar_ofertas()
    assert vieja["estado"] == "cancelada" and vieja["resultado"] == "sin_cobertura" and nueva["estado"] == "pendiente"
    assert est.paso_despacho() == [(nueva["id"], m["id"])]       # la oferta es para la petición nueva, no para la vieja


def test_repartidor_ve_cuantos_pedidos_esperan(est):
    m = mec(est, km=(0, 0))
    sol(est, km=(1, 0))                                          # dentro de su radio
    sol(est, km=(30, 0))                                         # muy lejos
    esp = est.snapshot("repartidor", m["id"])["repartidor"]["espera"]
    assert esp["cerca"] == 1 and esp["lejos"] == 1 and esp["pausa"] == 0
    est.paso_despacho()
    est.responder_oferta(m["id"], m["solicitud_id"], False)
    esp = est.snapshot("repartidor", m["id"])["repartidor"]["espera"]
    assert esp["pausa"] == 1 and esp["cerca"] == 0


def test_cancelar_libera_prestador(est):
    m = mec(est)
    s = sol(est)
    est.paso_despacho()
    est.responder_oferta(m["id"], s["id"], True)
    est.cancelar_solicitud(s["id"])
    assert s["estado"] == "cancelada" and m["estado"] == "libre" and m["solicitud_id"] is None


def test_no_se_puede_salir_de_turno_ocupado(est):
    m = mec(est)
    s = sol(est)
    est.paso_despacho()
    est.responder_oferta(m["id"], s["id"], True)
    with pytest.raises(ValueError):
        est.turno(m["id"], False)


# ------------------------------------------------------------------ niveles y escalamiento
def test_servicios_del_primer_nivel_incluyen_aire_bateria_y_gasolina():
    assert {"aire_llantas", "bateria_nueva", "gasolina"} <= set(motor.SIMPLES)
    assert motor.NIVEL_SERVICIO["grua"] == 2 and "mecanica_menor" not in motor.TIPOS
    assert set(motor.PRESTADORES) == {"repartidor", "grua"}                 # ya no hay rol de mecánico


def test_repartidor_no_necesita_ser_mecanico_ni_puede_dar_grua():
    m = est_nuevo().registrar_repartidor("Beto", ["paso_de_corriente", "gasolina", "grua"], prestador="repartidor")
    assert m["habilidades"] == ["paso_de_corriente", "gasolina"]


def est_nuevo():
    return Estado(":memory:", reloj=Reloj(), semilla=1)


def test_escalar_a_grua_y_taller_sugerido(est):
    con_todos_los_servicios(est)
    a = mec(est, "repartidor", hab=("diagnostico", "aire_llantas"))
    s = sol(est, tipo="diagnostico", via="calle")
    p0 = s["prioridad"]
    atender(est, a, s, "escalar_grua", "Humo del motor")
    assert s["estado"] == "escalada" and s["resultado"] == "escalada" and a["estado"] == "libre"
    h = est.solicitudes[s["hija_id"]]
    assert h["tipo"] == "grua" and h["padre_id"] == s["id"] and h["estado"] == "pendiente"
    assert (h["lat"], h["lon"]) == (s["lat"], s["lon"]) and h["prioridad"] == min(3, p0 + 1)
    assert "Humo del motor" in h["notas"]
    pub = est.snapshot("cliente", h["id"])["solicitud"]
    assert pub["taller"] and pub["taller"]["distancia_km"] >= 0
    # la atiende una grúa, no el repartidor
    assert est.paso_despacho() == []
    g = mec(est, "grua", hab=("grua",), km=(2, 0))
    assert est.paso_despacho() == [(h["id"], g["id"])]


def test_opciones_de_escalamiento_por_nivel(est):
    con_todos_los_servicios(est)
    a = mec(est, "a", hab=("aire_llantas",))
    g = mec(est, "g", hab=("grua",))
    assert est.opciones_escalar(a) == ["escalar_grua"]
    assert est.opciones_escalar(g) == []
    s = sol(est, tipo="grua")
    est.paso_despacho(); est.responder_oferta(g["id"], s["id"], True); est.avanzar(g["id"], "llegue", pin=est.solicitudes[g["solicitud_id"]]["pin"])
    with pytest.raises(ValueError):
        est.avanzar(g["id"], "escalar_grua")                      # la grúa ya es el último nivel


def test_repartidor_cercano_atiende_servicio_simple(est):
    est.config["radio_km"] = 20
    lejos = mec(est, "lejos", hab=("aire_llantas",), km=(6, 0))
    cerca = mec(est, "cerca", hab=("aire_llantas",), km=(0.5, 0))
    s = sol(est, km=(0, 0), tipo="aire_llantas")
    est.paso_despacho()
    assert s["repartidor_id"] == cerca["id"] and lejos["estado"] == "libre"


def test_metrica_porcentaje_resuelto_sin_grua(est):
    con_todos_los_servicios(est)
    a = mec(est, "a", hab=("aire_llantas", "diagnostico"))
    for _ in range(2):
        s = sol(est, km=(0, 0), tipo="aire_llantas"); atender(est, a, s, "termine")
    s = sol(est, km=(0, 0), tipo="diagnostico"); atender(est, a, s, "escalar_grua")
    m = est.panel()["metricas"]
    assert m["nivel1_resueltas"] == 2 and m["nivel1_escaladas"] == 1 and abs(m["pct_sin_grua"] - 2 / 3) < 1e-9


# ------------------------------------------------------------------ precios y cotización
def test_cotizar_gasolina_usa_el_precio_del_taller_cercano(est):
    lat, lon = punto(0, 0)
    t = est.agregar_taller("Mi taller", lat, lon, demo=False)
    est.actualizar_catalogo(t["id"], {"magna": {"litro": 25.0, "disponible": True}}, [])
    c = est.cotizar("gasolina", lat, lon, "magna", 8)
    assert c["taller"]["id"] == t["id"] and not c["referencia"]
    assert c["subtotal"] == 200.0 and c["servicio"] == est.config["precios"]["servicios"]["gasolina"] and c["total"] == 200.0 + c["servicio"]


def test_los_talleres_de_demostracion_no_fijan_precios_ni_se_le_indican_al_repartidor(est):
    lat, lon = punto(0, 0)
    assert any(x["demo"] for x in est.talleres.values())
    c = est.cotizar("gasolina", lat, lon, "magna", 5)
    assert c["taller"] is None and c["referencia"] and c["subtotal"] == round(5 * est.config["precios"]["combustibles"]["magna"]["litro"], 2)
    est.config["demo_en_cotizacion"] = True                        # solo para demostraciones
    assert est.cotizar("gasolina", lat, lon, "magna", 5)["taller"]["nombre"].startswith("Taller demo")


def test_cotizar_sin_taller_con_producto_usa_precio_de_referencia(est):
    est.talleres.clear()
    lat, lon = punto(0, 0)
    c = est.cotizar("gasolina", lat, lon, "premium", 10)
    assert c["referencia"] and c["taller"] is None
    assert c["subtotal"] == round(est.config["precios"]["combustibles"]["premium"]["litro"] * 10, 2)
    est.actualizar_precios_referencia(combustibles={"premium": 30}, servicios={"gasolina": 0})
    c = est.cotizar("gasolina", lat, lon, "premium", 10)
    assert c["total"] == 300.0


def test_cotizar_bateria_elige_la_mas_barata_con_inventario(est):
    est.talleres.clear()
    lat, lon = punto(0, 0)
    t = est.agregar_taller("Baterías", lat, lon)
    est.actualizar_catalogo(t["id"], {}, [
        dict(nombre="Marca A", categoria="estandar", precio=2500, stock=2),
        dict(nombre="Marca B", categoria="estandar", precio=2100, stock=0),       # sin inventario: no cuenta
        dict(nombre="Marca C", categoria="estandar", precio=2300, stock=1)])
    c = est.cotizar("bateria_nueva", lat, lon, "estandar")
    assert "Marca C" in c["concepto"] and c["subtotal"] == 2300 and c["taller"]["id"] == t["id"]
    assert est.cotizar("bateria_nueva", lat, lon, "camioneta")["referencia"]       # ese taller no tiene camioneta


def test_cotizar_aire_y_paso_de_corriente_llevan_solo_el_cargo_por_servicio(est):
    lat, lon = punto(0, 0)
    sv = est.config["precios"]["servicios"]
    for tipo in ("aire_llantas", "paso_de_corriente"):
        c = est.cotizar(tipo, lat, lon)
        assert c["subtotal"] == 0 and c["servicio"] == sv[tipo] and c["total"] == sv[tipo] and c["taller"] is None and not c["referencia"]
    est.actualizar_precios_referencia(servicios={"aire_llantas": 150})
    assert est.cotizar("aire_llantas", lat, lon)["total"] == 150


def test_cotizar_valida_entradas_y_servicios_apagados_no_llevan_precio(est):
    lat, lon = punto(0, 0)
    assert est.cotizar("diagnostico", lat, lon) is None and est.cotizar("grua", lat, lon) is None
    for args in [("gasolina", "inventado", 5), ("gasolina", "magna", 0), ("gasolina", "magna", 999), ("bateria_nueva", "inventada", None)]:
        with pytest.raises(ValueError):
            est.cotizar(args[0], lat, lon, args[1], args[2])


def test_solicitud_guarda_cotizacion_y_al_terminar_baja_el_inventario(est):
    est.talleres.clear()
    lat, lon = punto(0, 0)
    t = est.agregar_taller("Baterías", lat, lon)
    est.actualizar_catalogo(t["id"], {}, [dict(nombre="Marca A", categoria="compacto", precio=1800, stock=2)])
    r = mec(est, "rep", hab=("bateria_nueva",), km=(0, 0))
    la, lo = punto(1, 0)
    s = est.crear_solicitud("Ana", la, lo, "bateria_nueva", opcion="compacto")
    assert s["cotizacion"]["total"] == 1800 + est.config["precios"]["servicios"]["bateria_nueva"]
    vista = est.snapshot("taller", t["id"])["taller"]
    assert [p["id"] for p in vista["pedidos_activos"]] == [s["id"]]               # el taller ve el pedido que debe surtir
    atender(est, r, s)
    assert est.talleres[t["id"]]["baterias"][0]["stock"] == 1
    vista = est.snapshot("taller", t["id"])["taller"]
    assert vista["pedidos_activos"] == [] and len(vista["ventas"]) == 1 and vista["total_vendido"] == s["cotizacion"]["total"]


def test_cancelar_no_descuenta_inventario(est):
    est.talleres.clear()
    lat, lon = punto(0, 0)
    t = est.agregar_taller("Baterías", lat, lon)
    est.actualizar_catalogo(t["id"], {}, [dict(nombre="A", categoria="estandar", precio=2000, stock=1)])
    s = est.crear_solicitud("Ana", lat, lon, "bateria_nueva", opcion="estandar")
    est.cancelar_solicitud(s["id"])
    assert est.talleres[t["id"]]["baterias"][0]["stock"] == 1 and est.talleres[t["id"]]["ventas"] == []


# ------------------------------------------------------------------ talleres
def test_registro_de_taller_y_edicion_del_catalogo(est):
    lat, lon = punto(0, 0)
    t = est.agregar_taller("  Taller Lupita ", lat, lon, "55 1234 5678", "Calle 1, Col. Centro")
    assert t["nombre"] == "Taller Lupita" and t["telefono"] == "55 1234 5678" and not t["demo"]
    assert all(not c["disponible"] for c in t["combustibles"].values()) and all(b["stock"] == 0 for b in t["baterias"])
    est.actualizar_taller(t["id"], nombre="Lupita Auto", lat=lat + 0.001, lon=lon)
    assert est.talleres[t["id"]]["nombre"] == "Lupita Auto"
    with pytest.raises(ValueError):
        est.actualizar_catalogo(t["id"], {"magna": {"litro": 1, "disponible": True}}, [])         # precio absurdo
    with pytest.raises(ValueError):
        est.actualizar_catalogo(t["id"], {}, [dict(nombre="X", categoria="rara", precio=2000, stock=1)])
    with pytest.raises(ValueError):
        est.actualizar_catalogo(t["id"], {}, [dict(nombre="X", categoria="estandar", precio=2000, stock=-1)])
    with pytest.raises(KeyError):
        est.actualizar_taller("noexiste", nombre="x")


def test_talleres_demo_y_mas_cercano(est):
    assert len(est.talleres) == 4 and all(x["demo"] for x in est.talleres.values())
    lat, lon = punto(0, 0)
    t = est.taller_mas_cercano(lat, lon)
    assert t["distancia_km"] == min(motor.distancia_m(lat, lon, x["lat"], x["lon"]) / 1000 for x in est.talleres.values())
    est.agregar_taller("Mío", lat, lon)
    assert est.taller_mas_cercano(lat, lon)["nombre"] == "Mío"


# ------------------------------------------------------------------ algoritmos
def test_hungaro_reduce_espera_total_frente_a_voraz():
    """Mismo caso del ejemplo del simulador: el voraz toma al más cercano y deja a la otra solicitud con el lejano."""
    totales = {}
    for pol in ("voraz", "hungaro_sp"):
        r = Reloj(); e = Estado(":memory:", reloj=r, semilla=1)
        e.config["politica"] = pol
        e.config["radio_km"] = 20.0                    # el caso usa distancias de hasta 8 km
        mec(e, "m0", km=(0, 0)); mec(e, "m1", km=(5, 0))
        s0 = sol(e, km=(2, 0)); r.t += 1
        s1 = sol(e, km=(-3, 0))
        e.paso_despacho()
        totales[pol] = s0["eta_s"] + s1["eta_s"]
    assert totales["hungaro_sp"] < totales["voraz"] * 0.7


def test_prioridad():
    assert motor.prioridad("paso_de_corriente", "via_rapida", 23, False)[0] == 3
    assert motor.prioridad("paso_de_corriente", "via_rapida", 12, False)[0] == 2
    assert motor.prioridad("paso_de_corriente", "calle", 12, False)[0] == 1
    assert motor.prioridad("paso_de_corriente", "calle", 12, True)[0] == 3


def test_ciclo_con_bots(est):
    est.config.update(rechazo_bot=0.0, prob_escalar=0.0)
    est.crear_bots(4, "repartidor")
    s = sol(est, km=(0, 0), tipo="aire_llantas")
    for k in range(900):
        est.r.t += 1
        est.tick(1.0)
        est.expirar_ofertas()
        if k % 5 == 0:
            est.paso_despacho()
        if s["estado"] == "terminada":
            break
    assert s["estado"] == "terminada", s["estado"]
    assert est.panel()["metricas"]["atendidas"] == 1


def test_ciclo_con_escalamiento_de_bots(est):
    con_todos_los_servicios(est)
    est.config.update(rechazo_bot=0.0, prob_escalar=1.0)
    est.crear_bots(3, "repartidor"); est.crear_bots(1, "grua")
    s = sol(est, km=(0, 0), tipo="diagnostico")
    hija = None
    for k in range(2000):
        est.r.t += 1
        est.tick(1.0); est.expirar_ofertas()
        if k % 5 == 0:
            est.paso_despacho()
        hija = est.solicitudes.get(s["hija_id"]) if s["hija_id"] else None
        if hija and hija["estado"] == "terminada":
            break
    assert s["estado"] == "escalada" and hija and hija["estado"] == "terminada"
    assert est.repartidores[hija["repartidor_id"]]["prestador"] == "grua"


def test_eventos_guardados_en_bd(est):
    mec(est); sol(est)
    n = est.db.execute("SELECT COUNT(*) FROM eventos").fetchone()[0]
    assert n >= 2


# ------------------------------------------------------------------ búsqueda de cercanos
def test_cercanos_respeta_radio_y_habilidad(est):
    est.config["radio_km"] = 3.0
    mec(est, "cerca", km=(1, 0))
    mec(est, "lejos", km=(8, 0))                                   # fuera del radio
    mec(est, "sin_llanta", hab=("paso_de_corriente",), km=(0.5, 0))
    lat, lon = punto(0, 0)
    r = est.cercanos(lat, lon, "cambio_de_llanta")
    assert r["n"] == 1 and r["eta_min_s"] > 0 and r["repartidores"][0]["prestador"] == "repartidor"
    assert est.cercanos(lat, lon)["n"] == 2                        # sin filtrar por habilidad


def test_despacho_ignora_prestadores_fuera_de_radio(est):
    est.config["radio_km"] = 2.0
    mec(est, "lejos", km=(6, 0))
    s = sol(est, km=(0, 0))
    assert est.paso_despacho() == [] and s["estado"] == "pendiente"
    est.config["radio_km"] = 10.0
    assert len(est.paso_despacho()) == 1


def test_indice_h3_equivale_a_busqueda_exhaustiva(monkeypatch):
    import random
    rng = random.Random(7)
    pts = [(f"m{i}", LAT0 + rng.uniform(-0.12, 0.12), LON0 + rng.uniform(-0.12, 0.12)) for i in range(300)]
    for radio in (500, 1500, 5000, 12000):
        for _ in range(8):
            la, lo = LAT0 + rng.uniform(-0.1, 0.1), LON0 + rng.uniform(-0.1, 0.1)
            con = {i for i, _ in motor.IndiceEspacial(pts).cercanos(la, lo, radio)}
            exh = {i for i, a, b in pts if motor.distancia_m(la, lo, a, b) <= radio}
            assert con == exh
    monkeypatch.setattr(motor, "h3", None)                          # sin H3 el resultado es el mismo
    assert {i for i, _ in motor.IndiceEspacial(pts).cercanos(LAT0, LON0, 3000)} == \
           {i for i, a, b in pts if motor.distancia_m(LAT0, LON0, a, b) <= 3000}


# ------------------------------------------------------------------ API
def test_api_y_websocket():
    c = TestClient(app)
    cfg = c.get("/api/config").json()
    assert set(cfg["tipos"]) == {"gasolina", "aire_llantas", "paso_de_corriente"}               # solo tres servicios al público
    assert list(cfg["prestadores"]) == ["repartidor"] and set(cfg["prestadores"]["repartidor"]["permitidas"]) == set(cfg["tipos"])
    assert cfg["precios"]["combustibles"]["magna"]["litro"] > 0 and set(cfg["precios"]["servicios"]) >= set(cfg["tipos"])
    for ruta in ["/", "/cliente", "/repartidor", "/prestador", "/mecanico", "/taller", "/qr", "/negocio", "/panel"]:
        assert c.get(ruta).status_code == 200
    r = c.post("/api/repartidores", json={"nombre": "Luis", "habilidades": ["aire_llantas", "paso_de_corriente", "grua", "diagnostico"], "prestador": "repartidor", "vehiculo": VEH})
    mid = r.json()["id"]
    assert c.get(f"/api/repartidores/{mid}").json()["repartidor"]["habilidades"] == ["aire_llantas", "paso_de_corriente"]
    lat, lon = punto(0, 0)
    assert c.post(f"/api/repartidores/{mid}/turno", json={"activo": True, "lat": lat, "lon": lon}).status_code == 200
    la, lo = punto(1, 1)
    r = c.post("/api/solicitudes", json={"lat": la, "lon": lo, "tipo": "aire_llantas", **AUTO})            # sin nombre, vía ni notas: lo mínimo
    sid = r.json()["id"]
    assert r.json()["cotizacion"]["total"] == cfg["precios"]["servicios"]["aire_llantas"]
    from app.main import estado
    estado.paso_despacho()
    oferta = c.get(f"/api/repartidores/{mid}").json()
    assert oferta["solicitud"]["id"] == sid and oferta["solicitud"]["estado"] == "ofertada" and oferta["repartidor"]["espera"]["cerca"] == 0
    assert c.post(f"/api/repartidores/{mid}/respuesta", json={"solicitud_id": sid, "acepta": True}).status_code == 200
    cli = c.get(f"/api/solicitudes/{sid}").json()
    assert cli["solicitud"]["estado"] == "aceptada" and cli["repartidor"]["nombre"] == "Luis"
    assert c.post(f"/api/repartidores/{mid}/estado", json={"accion": "llegue", "pin": estado.solicitudes[sid]["pin"]}).status_code == 200
    assert c.post(f"/api/repartidores/{mid}/estado", json={"accion": "termine"}).status_code == 200
    assert c.get(f"/api/solicitudes/{sid}").json()["solicitud"]["estado"] == "terminada"
    with c.websocket_connect(f"/ws?rol=cliente&id={sid}") as ws:
        assert ws.receive_json()["solicitud"]["id"] == sid
    # validaciones
    for apagado in ("diagnostico", "grua", "bateria_nueva", "cambio_de_llanta"):
        assert c.post("/api/solicitudes", json={"lat": la, "lon": lo, "tipo": apagado}).status_code == 400, apagado
    assert c.post("/api/solicitudes", json={"lat": la, "lon": lo, "tipo": "inventado", **AUTO}).status_code == 400
    assert c.post("/api/solicitudes", json={"lat": 999, "lon": lo, "tipo": "gasolina", **AUTO}).status_code == 422
    assert c.get("/api/solicitudes/noexiste").status_code == 404
    assert c.post(f"/api/repartidores/{mid}/respuesta", json={"solicitud_id": sid, "acepta": True}).status_code == 400
    assert c.post("/api/repartidores", json={"nombre": "Luis", "habilidades": ["grua"], "prestador": "repartidor", "vehiculo": VEH}).status_code == 400
    assert c.post("/api/repartidores", json={"nombre": "Luis", "habilidades": ["aire_llantas"], "prestador": "mecanico", "vehiculo": VEH}).status_code == 400
    assert c.post("/api/panel/config", json={"politica": "xx"}).status_code == 400
    assert c.post("/api/panel/config", json={"politica": "voraz", "espera_max_s": 600, "reoferta_s": 60}).status_code == 200
    cfgp = c.get("/api/panel/estado").json()["config"]
    assert cfgp["politica"] == "voraz" and cfgp["espera_max_s"] == 600 and cfgp["reoferta_s"] == 60
    assert len(c.get("/api/talleres", params={"demo": True}).json()) >= 4 and all(not x["demo"] for x in c.get("/api/talleres").json())
    assert c.post("/api/panel/bots", json={"n": 2, "prestador": "inventado"}).status_code == 400


def test_api_escalada_cuando_se_reactivan_los_demas_servicios(monkeypatch):
    """La escalada a grúa sigue funcionando por si se reactiva: se enciende todo solo para esta prueba."""
    from app.main import estado
    monkeypatch.setitem(estado.config, "servicios_activos", list(motor.TIPOS))
    c = TestClient(app)
    mid = c.post("/api/repartidores", json={"nombre": "Luis", "habilidades": ["diagnostico"], "prestador": "repartidor", "vehiculo": VEH}).json()["id"]
    lat, lon = punto(0, 0)
    c.post(f"/api/repartidores/{mid}/turno", json={"activo": True, "lat": lat, "lon": lon})
    sid = c.post("/api/solicitudes", json={"lat": lat, "lon": lon, "tipo": "diagnostico", **AUTO, "via": "avenida"}).json()["id"]
    estado.paso_despacho()
    assert c.post(f"/api/repartidores/{mid}/respuesta", json={"solicitud_id": sid, "acepta": True}).status_code == 200
    c.post(f"/api/repartidores/{mid}/estado", json={"accion": "llegue", "pin": estado.solicitudes[sid]["pin"]})
    assert c.post(f"/api/repartidores/{mid}/estado", json={"accion": "escalar_grua", "nota": "No arranca"}).status_code == 200
    padre = c.get(f"/api/solicitudes/{sid}").json()["solicitud"]
    hija = c.get(f"/api/solicitudes/{padre['hija_id']}").json()["solicitud"]
    assert padre["estado"] == "escalada" and hija["tipo"] == "grua" and hija["taller"]["nombre"]


# ------------------------------------------------------------------ precios y cuentas del negocio
def test_precios_y_costos_se_guardan_y_sobreviven_al_reinicio(tmp_path):
    ruta = str(tmp_path / "d.db")
    e = Estado(ruta, semilla=1)
    e.actualizar_precios_referencia(combustibles={"magna": 25.5}, servicios={"aire_llantas": 140})
    e.guardar_costos({"hora_repartidor": 120, "minutos": {"aire_llantas": 20}})
    e.reiniciar()                                                    # «Reiniciar todo» del panel
    assert e.config["precios"]["servicios"]["aire_llantas"] == 140 and e.costos["hora_repartidor"] == 120
    e2 = Estado(ruta, semilla=1)                                     # y al reiniciar el servidor
    assert e2.config["precios"]["combustibles"]["magna"]["litro"] == 25.5 and e2.costos["minutos"]["aire_llantas"] == 20
    assert e2.costos["minutos"]["gasolina"] == motor.COSTOS_DEFAULT["minutos"]["gasolina"]       # lo no cambiado conserva su valor
    assert set(e2.ajustes()) == {"url_publica", "whatsapp", "telefono"}                           # los ajustes públicos no filtran precios ni costos


def test_guardar_costos_valida_y_no_guarda_nada_si_hay_un_error(est):
    antes = dict(est.costos)
    for malo in [dict(margen_objetivo=0.95), dict(hora_repartidor=-1), dict(minutos={"aire_llantas": 0}), dict(kit={"inventado": 5}), dict(costo_km=1000)]:
        with pytest.raises(ValueError):
            est.guardar_costos(malo)
    with pytest.raises(ValueError):
        est.guardar_costos(dict(hora_repartidor=100, margen_objetivo=2))                         # el primer valor es válido pero el segundo no
    assert est.costos["hora_repartidor"] == antes["hora_repartidor"]
    with pytest.raises(ValueError):
        est.actualizar_precios_referencia(servicios={"aire_llantas": 5000})
    with pytest.raises(ValueError):
        est.actualizar_precios_referencia(servicios={"inventado": 10})


def test_negocio_hace_las_cuentas_por_servicio(est):
    est.guardar_costos(dict(hora_repartidor=60, costo_km=2, km_ida_vuelta=10, margen_objetivo=0.5, gastos_fijos_mes=1000,
                            minutos={"aire_llantas": 30}, kit={"bomba": 200}, vida_util_servicios={"bomba": 200}))
    est.actualizar_precios_referencia(servicios={"aire_llantas": 100})
    f = next(x for x in est.negocio()["filas"] if x["clave"] == "aire_llantas")
    assert f["costo_tiempo"] == 30 and f["costo_transporte"] == 20 and f["costo_herramienta"] == 1.0 and f["costo"] == 51.0
    assert f["ganancia"] == 49.0 and abs(f["margen"] - 0.49) < 1e-9
    assert f["cargo_sugerido"] == 105 and f["equilibrio"] == math.ceil(1000 / 49)              # 51 / 0.5 = 102 -> sube a múltiplo de $5
    g5 = next(x for x in est.negocio()["filas"] if x["clave"] == "gasolina_5")
    assert g5["producto"] == round(5 * est.config["precios"]["combustibles"]["magna"]["litro"], 2) and g5["total"] == g5["producto"] + g5["cargo"]
    est.actualizar_precios_referencia(servicios={"aire_llantas": 40})                         # cobrar por debajo del costo se ve como pérdida
    f = next(x for x in est.negocio()["filas"] if x["clave"] == "aire_llantas")
    assert f["ganancia"] < 0 and f["equilibrio"] is None


def test_negocio_aprende_los_tiempos_reales_y_excluye_los_simulados(est):
    m = mec(est, "a", hab=("aire_llantas",))
    s = sol(est, km=(0, 0), tipo="aire_llantas")
    est.paso_despacho()
    est.r.t += 60                                                    # el cliente esperó 1 min a que alguien aceptara
    est.responder_oferta(m["id"], s["id"], True)
    est.r.t += 600; est.avanzar(m["id"], "llegue", pin=est.solicitudes[m["solicitud_id"]]["pin"])                   # 10 min de camino
    est.r.t += 300; est.avanzar(m["id"], "termine")                  # 5 min de servicio
    r = est.tiempos_reales()["aire_llantas"]
    assert r["n"] == 1 and abs(r["viaje_min"] - 10) < 1e-9 and abs(r["servicio_min"] - 5) < 1e-9 and abs(r["total_min"] - 15) < 1e-9 and abs(r["espera_min"] - 1) < 1e-9
    neg = est.negocio(usar_reales=True)
    f = next(x for x in neg["filas"] if x["clave"] == "aire_llantas")
    assert f["minutos"] == 15 and f["fuente"].startswith("real")
    assert next(x for x in est.negocio()["filas"] if x["clave"] == "aire_llantas")["fuente"] == "supuesto"
    assert neg["resumen"]["servicios"] == 1 and neg["resumen"]["cargos"] == est.config["precios"]["servicios"]["aire_llantas"]
    # un servicio de un repartidor simulado no cuenta para aprender
    est.crear_bots(1, "repartidor")
    bot = next(x for x in est.repartidores.values() if x["bot"])
    bot["habilidades"] = ["paso_de_corriente"]
    s2 = sol(est, km=(0.1, 0), tipo="paso_de_corriente")
    est.paso_despacho(); est.responder_oferta(bot["id"], s2["id"], True); est.avanzar(bot["id"], "llegue", pin=est.solicitudes[bot["solicitud_id"]]["pin"]); est.avanzar(bot["id"], "termine")
    assert "paso_de_corriente" not in est.tiempos_reales() and est.negocio()["resumen"]["simulados"] == 1


def test_api_negocio():
    c = TestClient(app)
    n = c.get("/api/negocio").json()
    assert [f["clave"] for f in n["filas"]] == ["gasolina_5", "gasolina_10", "aire_llantas", "paso_de_corriente"] and n["costos"]["margen_objetivo"] == 0.3
    r = c.post("/api/negocio", json={"hora_repartidor": 100, "minutos": {"aire_llantas": 20}})
    assert r.status_code == 200 and r.json()["costos"]["hora_repartidor"] == 100
    assert c.post("/api/negocio", json={"margen_objetivo": 5}).status_code == 400
    assert c.post("/api/negocio", json={"kit": {"inventado": 1}}).status_code == 400
    assert c.post("/api/panel/precios", json={"servicios": {"paso_de_corriente": 130}}).json()["servicios"]["paso_de_corriente"] == 130
    assert c.post("/api/panel/precios", json={"servicios": {"paso_de_corriente": -1}}).status_code == 400
    c.post("/api/negocio", json={"hora_repartidor": 90, "minutos": {"aire_llantas": 25}})
    c.post("/api/panel/precios", json={"servicios": {"paso_de_corriente": 120}})


def test_api_cercanos():
    c = TestClient(app)
    assert c.get("/api/cercanos", params={"lat": LAT0, "lon": LON0}).status_code == 200
    assert c.get("/api/cercanos", params={"lat": LAT0, "lon": LON0, "tipo": "inventado"}).status_code == 400
    assert c.get("/api/cercanos", params={"lat": 999, "lon": LON0}).status_code == 422


# ------------------------------------------------------------------ lugares con QR y contacto
def test_lugares_crear_listar_escanear_borrar(est):
    a = est.crear_lugar("  Gasolinera Centro ", *punto(0.5, 0.5))
    g = est.crear_lugar("Tarjetas del taller")                     # sin coordenadas: QR general
    assert a["nombre"] == "Gasolinera Centro" and not a["general"] and len(a["codigo"]) == 6
    assert g["general"] and g["lat"] is None
    assert {x["codigo"] for x in est.listar_lugares()} == {a["codigo"], g["codigo"]}
    assert est.escanear(a["codigo"])["escaneos"] == 1 and est.escanear(a["codigo"])["escaneos"] == 2
    assert est.escanear("noexiste") is None
    est.borrar_lugar(a["codigo"])
    assert est.lugar(a["codigo"]) is None
    with pytest.raises(KeyError):
        est.borrar_lugar(a["codigo"])


def test_lugares_validaciones(est):
    with pytest.raises(ValueError):
        est.crear_lugar("   ")
    with pytest.raises(ValueError):
        est.crear_lugar("X", 19.3, None)                           # coordenadas a medias
    with pytest.raises(ValueError):
        est.crear_lugar("X", 999, -99)


def test_los_lugares_sobreviven_al_reinicio_de_datos(est):
    a = est.crear_lugar("Esquina", *punto(0, 0))
    est.reiniciar()                                                # "Reiniciar todo" del panel no debe romper los QR impresos
    assert est.lugar(a["codigo"]) is not None


def test_ajustes_de_contacto_y_direccion(est):
    r = est.guardar_ajustes("https://auxilio.example.com/", "55 1234 5678", "(55) 1234-5678")
    assert r["url_publica"] == "https://auxilio.example.com" and r["whatsapp"] == "525512345678" and r["telefono"] == "(55) 1234-5678"
    assert est.guardar_ajustes(whatsapp="+52 1 55 1234 5678")["whatsapp"] == "5215512345678"      # con código de país
    assert est.guardar_ajustes(url_publica="")["url_publica"] == ""                                # se puede borrar
    for malo in [dict(url_publica="auxilio.com"), dict(url_publica="ftp://x.com"), dict(url_publica="https://x.com/?a=1"),
                 dict(whatsapp="12345"), dict(telefono="llamame!")]:
        with pytest.raises(ValueError):
            est.guardar_ajustes(**malo)


def test_el_lugar_viaja_con_la_solicitud_y_la_hija(est):
    con_todos_los_servicios(est)
    a = mec(est, "a", hab=("diagnostico",))
    lat, lon = punto(0, 0)
    s = est.crear_solicitud("Ana", lat, lon, "diagnostico", lugar="  Gasolinera Centro ")
    assert est.snapshot("cliente", s["id"])["solicitud"]["lugar"] == "Gasolinera Centro"
    atender(est, a, s, "escalar_grua", "No arranca")
    assert est.solicitudes[s["hija_id"]]["lugar"] == "Gasolinera Centro"


def test_api_qr_enlace_corto_y_letrero():
    c = TestClient(app)
    lat, lon = punto(0.3, 0.3)
    l = c.post("/api/lugares", json={"nombre": "Gasolinera Ñandú & Hijos", "lat": lat, "lon": lon}).json()
    g = c.post("/api/lugares", json={"nombre": "Tarjetas"}).json()
    assert c.post("/api/lugares", json={"nombre": " "}).status_code == 400
    assert c.post("/api/lugares", json={"nombre": "X", "lat": lat}).status_code == 400
    # el enlace corto manda al formulario con la ubicación y el nombre del lugar bien codificados
    r = c.get(f"/q/{l['codigo']}", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/cliente?")
    from urllib.parse import parse_qs, urlparse
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["lugar"] == ["Gasolinera Ñandú & Hijos"] and abs(float(q["lat"][0]) - lat) < 1e-5 and abs(float(q["lon"][0]) - lon) < 1e-5
    q = parse_qs(urlparse(c.get(f"/q/{g['codigo']}", follow_redirects=False).headers["location"]).query)
    assert "lat" not in q and q["lugar"] == ["Tarjetas"]                   # el QR general no fija ubicación
    assert c.get("/q/zzzzzz", follow_redirects=False).headers["location"] == "/cliente"        # código desconocido: no se deja a nadie sin ayuda
    lista = c.get("/api/lugares").json()
    assert next(x for x in lista["lugares"] if x["codigo"] == l["codigo"])["escaneos"] == 1
    # la imagen del QR es un SVG y cambia al configurar la dirección pública
    svg1 = c.get(f"/qr/{l['codigo']}.svg")
    assert svg1.status_code == 200 and svg1.headers["content-type"].startswith("image/svg+xml") and b"<svg" in svg1.content
    assert c.get("/qr/zzzzzz.svg").status_code == 404
    assert c.post("/api/ajustes", json={"url_publica": "https://auxilio.example.com", "whatsapp": "5512345678"}).status_code == 200
    info = c.get(f"/api/lugares/{l['codigo']}").json()
    assert info["url"] == f"https://auxilio.example.com/q/{l['codigo']}" and info["contacto"]["whatsapp"] == "525512345678"
    assert c.get(f"/qr/{l['codigo']}.svg").content != svg1.content
    assert c.get("/api/lugares").json()["publica"] is True
    assert c.get("/api/config").json()["contacto"]["whatsapp"] == "525512345678" and "url_publica" not in c.get("/api/config").json()["contacto"]
    assert c.post("/api/ajustes", json={"url_publica": "no-es-url"}).status_code == 400
    for ruta in ["/qr", f"/letrero/{l['codigo']}"]:
        assert c.get(ruta).status_code == 200
    assert c.delete(f"/api/lugares/{l['codigo']}").status_code == 200 and c.delete(f"/api/lugares/{l['codigo']}").status_code == 404
    c.post("/api/ajustes", json={"url_publica": "", "whatsapp": "", "telefono": ""})


def test_es_publica():
    from app.main import es_publica
    assert es_publica("https://auxilio.example.com") and es_publica("https://8.8.8.8")
    for no in ["http://auxilio.example.com", "https://localhost:8000", "http://127.0.0.1:8000", "https://192.168.1.20", "https://10.0.0.5", "https://mi-pc.local"]:
        assert not es_publica(no), no
    c = TestClient(app)
    c.post("/api/panel/solicitud_aleatoria")
    s = c.post("/api/solicitudes", json={"lat": LAT0, "lon": LON0, "tipo": "aire_llantas", **AUTO, "lugar": "Gasolinera Centro"}).json()["id"]
    assert c.get(f"/api/solicitudes/{s}").json()["solicitud"]["lugar"] == "Gasolinera Centro"


# ------------------------------------------------------------------ protección para publicar en internet
@pytest.fixture
def publico(monkeypatch):
    """App publicada: con contraseña, código de colaboradores y un limitador limpio."""
    from app import seguridad
    monkeypatch.setenv("ADMIN_PASSWORD", "clave-larga-123")
    monkeypatch.setenv("CODIGO_COLABORADORES", "cod-colab")
    monkeypatch.setattr(seguridad, "limitador", seguridad.Limitador())
    return TestClient(app)


def test_sin_contrasena_la_app_sigue_abierta_para_uso_local():
    c = TestClient(app)
    assert c.get("/panel", follow_redirects=False).status_code == 200 and c.get("/api/panel/estado").status_code == 200
    assert c.get("/api/sesion").json() == {"publico": False, "admin": True}
    assert "Panel de demostración" in c.get("/").text or "Pedir ayuda" in c.get("/").text         # en local / es el menú
    assert c.get("/menu").status_code == 200 and c.get("/salud").json() == {"ok": True}


def test_modo_publico_protege_las_rutas_del_dueno(publico):
    c = publico
    for ruta in ["/panel", "/qr", "/negocio", "/menu", "/letrero/abc123"]:
        r = c.get(ruta, follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"].startswith("/login?next="), ruta
    for ruta in ["/api/panel/estado", "/api/lugares", "/api/negocio", "/api/ajustes", "/api/cercanos?lat=19&lon=-99&tipo=aire_llantas", "/qr/abc123.svg"]:
        assert c.get(ruta, follow_redirects=False).status_code in (401, 302), ruta
    assert c.post("/api/panel/reiniciar").status_code == 401 and c.post("/api/panel/bots", json={"n": 1}).status_code == 401
    assert c.post("/api/lugares", json={"nombre": "x"}).status_code == 401 and c.post("/api/ajustes", json={"telefono": "1"}).status_code == 401
    assert c.post("/api/negocio", json={"costo_km": 5}).status_code == 401 and c.post("/api/panel/precios", json={"servicios": {"gasolina": 1}}).status_code == 401
    assert c.get("/static/panel.html").status_code == 404 and c.get("/static/qr.html").status_code == 404      # tampoco como archivos sueltos
    assert c.get("/api/sesion").json() == {"publico": True, "admin": False}


def test_modo_publico_deja_abierto_lo_que_necesita_el_cliente(publico):
    c = publico
    lat, lon = punto(0, 0)
    for ruta in ["/cliente", "/login", "/salud", "/static/comun.js", "/api/config", f"/api/cotizar?lat={lat}&lon={lon}&tipo=aire_llantas"]:
        assert c.get(ruta).status_code == 200, ruta
    assert "Pedir ayuda" in c.get("/").text and "Panel de demostración" not in c.get("/").text            # / es la pantalla del cliente
    l = estado_lugar()
    assert c.get(f"/q/{l}", follow_redirects=False).status_code == 302
    r = c.post("/api/solicitudes", json={"lat": lat, "lon": lon, "tipo": "aire_llantas", **AUTO})
    assert r.status_code == 200
    sid = r.json()["id"]
    assert len(sid) == 12 and c.get(f"/api/solicitudes/{sid}").status_code == 200 and c.post(f"/api/solicitudes/{sid}/cancelar").status_code == 200
    cfg = c.get("/api/config").json()
    assert "url_publica" not in cfg["contacto"] and cfg["requiere_codigo"] is True
    h = c.get("/cliente").headers
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY" and h["referrer-policy"] == "strict-origin-when-cross-origin"


def estado_lugar():
    from app.main import estado
    return estado.crear_lugar("Prueba pública", *punto(0.1, 0.1))["codigo"]


def test_login_abre_el_acceso_y_logout_lo_cierra(publico):
    c = publico
    assert c.post("/api/login", json={"password": "mala"}).status_code == 401
    r = c.post("/api/login", json={"password": "clave-larga-123"})
    assert r.status_code == 200 and "admin_sesion" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"] and "samesite=lax" in r.headers["set-cookie"].lower()
    assert "secure" not in r.headers["set-cookie"].lower()                                               # por http local no se marca Secure
    for ruta in ["/panel", "/qr", "/negocio", "/menu", "/api/panel/estado", "/api/lugares"]:
        assert c.get(ruta, follow_redirects=False).status_code == 200, ruta
    assert c.get("/api/sesion").json() == {"publico": True, "admin": True}
    c.post("/api/logout")
    assert c.get("/panel", follow_redirects=False).status_code == 302 and c.get("/api/sesion").json()["admin"] is False


def test_la_cookie_va_marcada_secure_detras_de_https(publico):
    r = publico.post("/api/login", json={"password": "clave-larga-123"}, headers={"x-forwarded-proto": "https"})
    assert "secure" in r.headers["set-cookie"].lower()


def test_una_cookie_falsa_o_de_otra_contrasena_no_sirve(publico, monkeypatch):
    c = publico
    c.cookies.set("admin_sesion", "inventada")
    assert c.get("/api/panel/estado").status_code == 401
    c.cookies.clear()
    c.post("/api/login", json={"password": "clave-larga-123"})
    assert c.get("/api/panel/estado").status_code == 200
    monkeypatch.setenv("ADMIN_PASSWORD", "otra-clave-nueva")                                             # al cambiar la contraseña caen todas las sesiones
    assert c.get("/api/panel/estado").status_code == 401


def test_el_login_limita_los_intentos(publico):
    for _ in range(5):
        assert publico.post("/api/login", json={"password": "mala"}).status_code == 401
    assert publico.post("/api/login", json={"password": "mala"}).status_code == 429
    assert publico.post("/api/login", json={"password": "clave-larga-123"}).status_code == 429          # ni la buena pasa mientras dure el bloqueo


def test_websocket_del_panel_solo_para_el_dueno(publico):
    from starlette.websockets import WebSocketDisconnect
    c = publico
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws?rol=panel"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws"):                                                                 # sin rol también entrega el panel
            pass
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws?rol=inventado"):
            pass
    with c.websocket_connect("/ws?rol=cliente&id=nada") as ws:                                           # el cliente sí, con su propio id
        assert ws.receive_json()["solicitud"] is None
    c.post("/api/login", json={"password": "clave-larga-123"})
    with c.websocket_connect("/ws?rol=panel") as ws:
        assert "repartidores" in ws.receive_json()


def test_registro_de_repartidores_y_talleres_pide_el_codigo(publico):
    c = publico
    lat, lon = punto(0, 0)
    rep = {"nombre": "Luis", "habilidades": ["aire_llantas"], "prestador": "repartidor", "vehiculo": VEH}
    tal = {"nombre": "Taller", "lat": lat, "lon": lon}
    assert c.post("/api/repartidores", json=rep).status_code == 403
    assert c.post("/api/repartidores", json={**rep, "codigo": "mal"}).status_code == 403
    assert c.post("/api/repartidores", json={**rep, "codigo": "cod-colab"}).status_code == 200
    assert c.post("/api/talleres", json=tal).status_code == 403
    assert c.post("/api/talleres", json={**tal, "codigo": "cod-colab"}).status_code == 200


def test_adivinar_el_codigo_tiene_limite(publico):
    rep = {"nombre": "Luis", "habilidades": ["aire_llantas"], "prestador": "repartidor", "vehiculo": VEH}
    for i in range(10):
        assert publico.post("/api/repartidores", json={**rep, "codigo": f"x{i}"}).status_code == 403
    assert publico.post("/api/repartidores", json={**rep, "codigo": "cod-colab"}).status_code == 429


def test_sin_codigo_configurado_cualquiera_puede_registrarse(monkeypatch):
    monkeypatch.delenv("CODIGO_COLABORADORES", raising=False)
    c = TestClient(app)
    assert c.post("/api/repartidores", json={"nombre": "Luis Pérez", "habilidades": ["aire_llantas"], "vehiculo": VEH}).status_code == 200 and c.get("/api/config").json()["requiere_codigo"] is False


def test_limite_de_pedidos_por_conexion(publico, monkeypatch):
    monkeypatch.setenv("LIMITE_PEDIDOS_HORA", "2")
    lat, lon = punto(0, 0)
    cuerpo = {"lat": lat, "lon": lon, "tipo": "aire_llantas", **AUTO}
    assert publico.post("/api/solicitudes", json=cuerpo).status_code == 200 and publico.post("/api/solicitudes", json=cuerpo).status_code == 200
    r = publico.post("/api/solicitudes", json=cuerpo)
    assert r.status_code == 429 and "llámanos" in r.json()["detail"]
    # otra conexión distinta (detrás de un proxy se usa la última IP de X-Forwarded-For) no se ve afectada; una IP falsa al inicio no sirve para evadir el límite
    assert publico.post("/api/solicitudes", json=cuerpo, headers={"x-forwarded-for": "203.0.113.50"}).status_code == 200
    assert publico.post("/api/solicitudes", json=cuerpo, headers={"x-forwarded-for": "1.2.3.4, 198.51.100.7"}).status_code == 200
    assert publico.post("/api/solicitudes", json=cuerpo, headers={"x-forwarded-for": "9.9.9.9, 198.51.100.7"}).status_code == 200
    assert publico.post("/api/solicitudes", json=cuerpo, headers={"x-forwarded-for": "8.8.8.8, 198.51.100.7"}).status_code == 429


def test_el_limitador():
    from app.seguridad import Limitador
    l = Limitador()
    assert l.permitir("a", 2, 10, ahora=0) and l.permitir("a", 2, 10, ahora=1) and not l.permitir("a", 2, 10, ahora=2)
    assert l.permitir("a", 2, 10, ahora=12)                                                              # pasada la ventana vuelve a caber
    assert l.permitir("b", 2, 10, ahora=2) and not l.excedido("b", 2, 10, ahora=3)


def test_los_ids_son_largos():
    est = Estado(":memory:", semilla=1)
    t = est.agregar_taller("Taller", *punto(0, 0))
    assert len(t["id"]) == 12 and len(est.crear_lugar("x")["codigo"]) == 6


def test_render_yaml_tiene_lo_necesario():
    import re
    from pathlib import Path
    y = (Path(__file__).parent.parent / "render.yaml").read_text(encoding="utf-8")
    for pieza in ["runtime: python", "healthCheckPath: /salud", "mountPath: /var/data", "DESPACHO_DB", "ADMIN_PASSWORD", "CODIGO_COLABORADORES",
                  "--proxy-headers", "$PORT", "pip install -r requirements.txt"]:
        assert pieza in y, pieza
    assert re.search(r"plan: starter", y) and "plan: free" not in y                                      # el gratuito borraría el disco


def test_la_politica_de_referencia_permite_que_openstreetmap_vea_el_dominio(publico):
    """Con same-origin los mapas daban 403 (osm.wiki/Blocked): el navegador debe mandar al menos el dominio a otros sitios."""
    for ruta in ["/cliente", "/login", "/salud", "/static/comun.js"]:
        assert publico.get(ruta).headers["referrer-policy"] == "strict-origin-when-cross-origin", ruta
    from pathlib import Path
    assert "referrerPolicy" in (Path(__file__).parent.parent / "app" / "static" / "comun.js").read_text(encoding="utf-8")


@pytest.mark.parametrize("guardada", ["clave-larga-123", "  clave-larga-123  ", "clave-larga-123\n", '"clave-larga-123"', "'clave-larga-123'", ' "clave-larga-123" '])
def test_la_contrasena_tolera_espacios_y_comillas_al_pegarla_en_el_hosting(monkeypatch, guardada):
    from app import seguridad
    monkeypatch.setenv("ADMIN_PASSWORD", guardada)
    monkeypatch.setattr(seguridad, "limitador", seguridad.Limitador())
    c = TestClient(app)
    assert c.post("/api/login", json={"password": "clave-larga-123"}).status_code == 200
    assert c.post("/api/login", json={"password": "  clave-larga-123 "}).status_code == 200            # y al escribirla con un espacio de más
    assert c.post("/api/login", json={"password": "clave-larga-124"}).status_code == 401
    assert c.post("/api/login", json={"password": ""}).status_code == 401


def test_el_diagnostico_del_registro_no_revela_la_contrasena(monkeypatch):
    from app import seguridad
    monkeypatch.setenv("ADMIN_PASSWORD", ' "secreto-123" ')
    d = seguridad.diagnostico("ADMIN_PASSWORD")
    assert d == {"definida": True, "caracteres": 11, "espacios_extra": True, "comillas": True} and "secreto" not in str(d)
    monkeypatch.delenv("ADMIN_PASSWORD")
    assert seguridad.diagnostico("ADMIN_PASSWORD")["definida"] is False and not seguridad.modo_publico()
    monkeypatch.setenv("ADMIN_PASSWORD", "   ")                                                       # solo espacios cuenta como no definida
    assert not seguridad.modo_publico()


def test_un_login_fallido_deja_un_registro_con_el_largo_pero_no_el_valor(publico, caplog):
    import logging
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        publico.post("/api/login", json={"password": "mala-clave"})
    msg = " ".join(r.getMessage() for r in caplog.records)
    assert "10 caracteres" in msg and "15 caracteres" not in msg.split("tiene")[0] and "mala-clave" not in msg and "clave-larga-123" not in msg


# ------------------------------------------------------------------ identificación: placas y colores
def test_normalizar_placa_y_validar_color():
    assert motor.normalizar_placa(" abc-123 d ") == "ABC123D" and motor.normalizar_placa("1ab.23") == "1AB23"
    for mala in ["", "AB1", "ABCDEFGHI", "AB#123", "ÑAB123"]:
        with pytest.raises(ValueError):
            motor.normalizar_placa(mala)
    assert motor.validar_color(" Blanco ") == "blanco" and motor.validar_color("CAFÉ") == "café"
    for malo in ["", "morado fosforescente", "<b>rojo</b>"]:
        with pytest.raises(ValueError):
            motor.validar_color(malo)


def test_el_pedido_guarda_la_placa_y_el_color_normalizados(est):
    lat, lon = punto(0, 0)
    s = est.crear_solicitud("Ana", lat, lon, "aire_llantas", placa="abc-123d", color="Rojo")
    assert s["vehiculo"] == {"placa": "ABC123D", "color": "rojo"}
    for malo in [dict(placa="x", color="rojo"), dict(placa="ABC123", color="turquesa"), dict(placa="ABC123", color="")]:
        with pytest.raises(ValueError):
            est.crear_solicitud("Ana", lat, lon, "aire_llantas", **malo)


def test_el_vehiculo_del_repartidor_se_valida(est):
    m = est.registrar_repartidor("Beto", ["aire_llantas"], vehiculo={"tipo": "Moto", "color": "negro", "placa": "xy-z98", "modelo": "  Italika   FT150 "})
    assert m["vehiculo"] == {"tipo": "moto", "color": "negro", "placa": "XYZ98", "modelo": "Italika FT150"}
    b = est.registrar_repartidor("Lalo", ["aire_llantas"], vehiculo={"tipo": "bicicleta", "color": "azul", "placa": ""})
    assert b["vehiculo"]["placa"] == ""                                    # en bicicleta o a pie no hay placa que pedir
    for malo in [{"tipo": "moto", "color": "negro", "placa": ""}, {"tipo": "tanque", "color": "negro", "placa": "ABC123"},
                 {"tipo": "auto", "color": "invisible", "placa": "ABC123"}, {"tipo": "", "color": "negro", "placa": "ABC123"}]:
        with pytest.raises(ValueError):
            est.registrar_repartidor("X", ["aire_llantas"], vehiculo=malo)


def test_cada_parte_ve_los_datos_de_la_otra_solo_despues_de_aceptar(est):
    est.talleres.clear()
    m = est.registrar_repartidor("Beto", ["aire_llantas"], vehiculo={"tipo": "moto", "color": "negro", "placa": "XYZ98", "modelo": "Italika FT150"})
    lat, lon = punto(0, 0)
    est.turno(m["id"], True, *punto(0.5, 0))
    s = est.crear_solicitud("Ana", lat, lon, "aire_llantas", placa="ABC123D", color="blanco")
    est.paso_despacho()
    # en la oferta: el repartidor todavía NO ve la placa del cliente, y el cliente todavía NO ve al repartidor
    oferta = est.snapshot("repartidor", m["id"])
    assert oferta["solicitud"]["estado"] == "ofertada" and "vehiculo_cliente" not in oferta["solicitud"]
    assert est.snapshot("cliente", s["id"])["repartidor"] is None
    est.responder_oferta(m["id"], s["id"], True)
    # aceptado: ahora sí, ambos se pueden reconocer
    rep_ve = est.snapshot("repartidor", m["id"])["solicitud"]
    assert rep_ve["vehiculo_cliente"] == {"placa": "ABC123D", "color": "blanco"}
    cli_ve = est.snapshot("cliente", s["id"])["repartidor"]
    assert cli_ve["nombre"] == "Beto" and cli_ve["vehiculo"] == {"tipo": "moto", "color": "negro", "placa": "XYZ98", "modelo": "Italika FT150"}
    est.avanzar(m["id"], "llegue", pin=est.solicitudes[m["solicitud_id"]]["pin"])
    assert est.snapshot("cliente", s["id"])["repartidor"]["vehiculo"]["placa"] == "XYZ98"
    est.avanzar(m["id"], "termine")
    assert est.snapshot("cliente", s["id"])["repartidor"] is None          # al terminar ya no se ve
    assert "vehiculo_cliente" not in (est.snapshot("repartidor", m["id"])["solicitud"] or {})


def test_la_placa_del_cliente_no_se_filtra_a_otros(est):
    est.talleres.clear()
    t = est.agregar_taller("Gasolinera", *punto(0, 0))
    est.actualizar_catalogo(t["id"], {"magna": {"litro": 24, "disponible": True}}, [])
    m = est.registrar_repartidor("Beto", ["gasolina"], vehiculo={"tipo": "moto", "color": "negro", "placa": "XYZ98", "modelo": "Italika FT150"})
    otro = est.registrar_repartidor("Otro", ["gasolina"], vehiculo={"tipo": "moto", "color": "rojo", "placa": "OTR123", "modelo": "Vento Z"})
    est.turno(m["id"], True, *punto(0.3, 0)); est.turno(otro["id"], True, *punto(9, 9))
    s = est.crear_solicitud("Ana", *punto(0, 0), "gasolina", opcion="magna", cantidad=5, placa="SECRETA1", color="azul", )
    est.config["demo_en_cotizacion"] = False
    est.paso_despacho()
    est.responder_oferta(m["id"], s["id"], True)
    assert "SECRETA1" not in str(est.snapshot("repartidor", otro["id"]))        # otro repartidor no la ve
    assert "SECRETA1" not in str(est.snapshot("taller", t["id"]))                # el taller tampoco, aunque vea el pedido
    assert "SECRETA1" not in str(est.panel())                                    # ni sale en el panel general
    assert "SECRETA1" in str(est.snapshot("repartidor", m["id"]))                # solo el repartidor asignado


def test_api_exige_nombre_placa_color_y_vehiculo():
    c = TestClient(app)
    la, lo = punto(1, 1)
    base = {"lat": la, "lon": lo, "tipo": "aire_llantas"}
    assert c.post("/api/solicitudes", json={**base, "placa": "ABC123", "color": "rojo"}).status_code == 400            # sin nombre
    assert c.post("/api/solicitudes", json={**base, "nombre": " ", "placa": "ABC123", "color": "rojo"}).status_code == 400
    assert c.post("/api/solicitudes", json={**base, "nombre": "Ana"}).status_code == 400                               # sin placa
    assert c.post("/api/solicitudes", json={**base, "nombre": "Ana", "placa": "ABC123"}).status_code == 400            # sin color
    assert c.post("/api/solicitudes", json={**base, "nombre": "Ana", "placa": "AB", "color": "rojo"}).status_code == 400
    assert c.post("/api/solicitudes", json={**base, "nombre": "Ana", "placa": "ABC123", "color": "morado"}).status_code == 400
    ok = c.post("/api/solicitudes", json={**base, "nombre": "  Ana   Torres ", "placa": "abc 123", "color": "Rojo"})
    assert ok.status_code == 200
    rep = {"habilidades": ["aire_llantas"], "prestador": "repartidor", "vehiculo": VEH}
    assert c.post("/api/repartidores", json={**rep, "nombre": ""}).status_code == 400                                  # sin nombre
    assert c.post("/api/repartidores", json={"nombre": "Luis", "habilidades": ["aire_llantas"], "prestador": "repartidor"}).status_code == 400   # sin vehículo
    sin_modelo = {"tipo": "moto", "color": "negro", "placa": "XYZ98"}
    assert c.post("/api/repartidores", json={**rep, "nombre": "Luis", "vehiculo": sin_modelo}).status_code == 400      # moto sin marca y modelo
    assert c.post("/api/repartidores", json={**rep, "nombre": "Luis", "vehiculo": {**sin_modelo, "placa": ""}}).status_code == 400
    assert c.post("/api/repartidores", json={**rep, "nombre": "Luis", "vehiculo": {"tipo": "bicicleta", "color": "azul"}}).status_code == 200   # bici: sin placa ni modelo
    cfg = c.get("/api/config").json()
    assert "blanco" in cfg["colores"] and set(cfg["tipos_vehiculo"]) == {"moto", "auto", "bicicleta", "a_pie"}


def test_bots_y_pedidos_de_prueba_traen_placa(est):
    est.crear_bots(2, "repartidor")
    assert all(m["vehiculo"] and m["vehiculo"]["placa"].startswith("SIM") for m in est.repartidores.values() if m["bot"])
    s = est.solicitud_aleatoria()
    assert s["vehiculo"]["placa"].startswith("PRB")


# ------------------------------------------------------------------ modelo del vehículo, nombres y PIN
def test_validar_modelo():
    assert motor.validar_modelo("  Italika   FT150 ") == "Italika FT150" and motor.validar_modelo("Honda CB-125/F") == "Honda CB-125/F"
    for malo in ["", "A", "<b>moto</b>", "x" * 31, "Moto; DROP TABLE"]:
        with pytest.raises(ValueError):
            motor.validar_modelo(malo)


def test_el_modelo_es_obligatorio_en_moto_y_auto_pero_no_en_bicicleta(est):
    for tipo in ("moto", "auto"):
        with pytest.raises(ValueError):
            est.registrar_repartidor("X", ["aire_llantas"], vehiculo={"tipo": tipo, "color": "negro", "placa": "ABC123"})
    b = est.registrar_repartidor("Lalo", ["aire_llantas"], vehiculo={"tipo": "a_pie", "color": "azul", "placa": "", "modelo": ""})
    assert b["vehiculo"]["modelo"] == ""


def _aceptado(est, **kw):
    """Un pedido ya aceptado por un repartidor con vehículo, con lo mínimo para probar identificación."""
    est.talleres.clear()
    m = est.registrar_repartidor("Beto Ramírez", ["aire_llantas"], vehiculo={"tipo": "moto", "color": "negro", "placa": "XYZ98", "modelo": "Italika FT150"})
    est.turno(m["id"], True, *punto(0.5, 0))
    s = est.crear_solicitud("Ana Torres", *punto(0, 0), "aire_llantas", placa="ABC123D", color="blanco")
    est.paso_despacho()
    return m, s


def test_el_cliente_ve_nombre_modelo_color_y_placa_de_quien_llega(est):
    m, s = _aceptado(est)
    assert est.snapshot("cliente", s["id"])["repartidor"] is None                                       # todavía no aceptó
    est.responder_oferta(m["id"], s["id"], True)
    r = est.snapshot("cliente", s["id"])["repartidor"]
    assert r["nombre"] == "Beto Ramírez" and r["vehiculo"] == {"tipo": "moto", "color": "negro", "placa": "XYZ98", "modelo": "Italika FT150"}


def test_el_repartidor_ve_el_nombre_del_cliente_solo_despues_de_aceptar(est):
    m, s = _aceptado(est)
    oferta = est.snapshot("repartidor", m["id"])["solicitud"]
    assert oferta["estado"] == "ofertada" and oferta["nombre"] == "" and "cliente_nombre" not in oferta and "Ana" not in str(oferta)
    est.responder_oferta(m["id"], s["id"], True)
    ver = est.snapshot("repartidor", m["id"])["solicitud"]
    assert ver["cliente_nombre"] == "Ana Torres" and ver["vehiculo_cliente"] == {"placa": "ABC123D", "color": "blanco"}


def test_el_taller_no_ve_el_nombre_del_cliente(est):
    est.talleres.clear()
    t = est.agregar_taller("Gasolinera", *punto(0, 0))
    est.actualizar_catalogo(t["id"], {"magna": {"litro": 24, "disponible": True}}, [])
    s = est.crear_solicitud("Nombre Secreto", *punto(0, 0), "gasolina", opcion="magna", cantidad=5, placa="ABC123D", color="azul")
    vista = est.snapshot("taller", t["id"])["taller"]
    assert [p["id"] for p in vista["pedidos_activos"]] == [s["id"]] and "Secreto" not in str(vista)


def test_llegar_exige_el_pin_que_ve_el_cliente(est):
    m, s = _aceptado(est)
    est.responder_oferta(m["id"], s["id"], True)
    pin = est.snapshot("cliente", s["id"])["solicitud"]["pin"]
    assert len(pin) == 4 and pin.isdigit() and pin == s["pin"]
    for i, mal in enumerate((None, "", "abc", "12"), start=1):                                       # 4 fallos: todavía quedan intentos
        with pytest.raises(ValueError, match="PIN incorrecto"):
            est.avanzar(m["id"], "llegue", pin=mal)
        assert s["pin_intentos"] == i and s["estado"] == "aceptada"                                  # los fallos se cuentan y no avanzan nada
    est.avanzar(m["id"], "llegue", pin=f" {pin} ")                                                  # con un espacio de más también vale
    assert s["estado"] == "en_sitio"


def test_el_pin_se_bloquea_tras_cinco_intentos(est):
    m, s = _aceptado(est)
    est.responder_oferta(m["id"], s["id"], True)
    falso = "0000" if s["pin"] != "0000" else "1111"
    for i in range(5):
        with pytest.raises(ValueError, match="PIN incorrecto"):
            est.avanzar(m["id"], "llegue", pin=falso)
    with pytest.raises(ValueError, match="Demasiados intentos"):
        est.avanzar(m["id"], "llegue", pin=s["pin"])                    # ni el PIN bueno sirve ya: hay que cancelar o llamar al administrador
    assert s["estado"] == "aceptada"
    est.cancelar_solicitud(s["id"])                                     # el cliente siempre puede cancelar
    assert s["estado"] == "cancelada"


def test_el_pin_solo_lo_ve_el_cliente_y_solo_hasta_que_llega_el_repartidor(est):
    m, s = _aceptado(est)
    assert "pin" not in est.snapshot("cliente", s["id"])["solicitud"]                                 # en la oferta aún no
    est.responder_oferta(m["id"], s["id"], True)
    assert est.snapshot("cliente", s["id"])["solicitud"]["pin"] == s["pin"]
    for vista in (est.snapshot("repartidor", m["id"]), est.panel()):
        assert "'pin'" not in str(vista), "el PIN no debe salir en esta vista"             # ni el repartidor ni el panel lo ven
    est.avanzar(m["id"], "llegue", pin=s["pin"])
    assert "pin" not in est.snapshot("cliente", s["id"])["solicitud"]                                 # al llegar ya no se muestra


def test_sin_requiere_pin_no_se_pide(est):
    est.config["requiere_pin"] = False
    m, s = _aceptado(est)
    est.responder_oferta(m["id"], s["id"], True)
    est.avanzar(m["id"], "llegue")
    assert s["estado"] == "en_sitio"


def test_los_repartidores_simulados_si_pueden_llegar(est):
    est.crear_bots(1, "repartidor")
    bot = next(x for x in est.repartidores.values() if x["bot"])
    assert bot["vehiculo"]["modelo"]
    est.config.update(rechazo_bot=0.0, prob_escalar=0.0)
    s = est.crear_solicitud("Ana", *punto(0, 0), "aire_llantas", placa="ABC123", color="rojo")
    bot["lat"], bot["lon"] = punto(0.2, 0)
    est.paso_despacho()
    est.responder_oferta(bot["id"], s["id"], True)
    est.avanzar(bot["id"], "llegue", pin=s["pin"])
    assert s["estado"] == "en_sitio"


def test_api_pin_nombres_y_modelo_de_punta_a_punta():
    from app.main import estado
    estado.reiniciar()                    # el estado de la app es global: así no heredamos pedidos ni repartidores de otras pruebas
    c = TestClient(app)
    veh = {"tipo": "moto", "color": "negro", "placa": "pin 123", "modelo": "Italika FT150"}
    mid = c.post("/api/repartidores", json={"nombre": "Beto Ramírez", "habilidades": ["aire_llantas"], "vehiculo": veh}).json()["id"]
    c.post(f"/api/repartidores/{mid}/turno", json={"activo": True, "lat": punto(0.4, 0)[0], "lon": punto(0.4, 0)[1]})
    la, lo = punto(0, 0)
    sid = c.post("/api/solicitudes", json={"lat": la, "lon": lo, "tipo": "aire_llantas", "nombre": "Ana Torres", "placa": "ABC123D", "color": "blanco"}).json()["id"]
    estado.paso_despacho()
    assert c.post(f"/api/repartidores/{mid}/respuesta", json={"solicitud_id": sid, "acepta": True}).status_code == 200
    cli = c.get(f"/api/solicitudes/{sid}").json()
    pin = cli["solicitud"]["pin"]
    assert cli["repartidor"]["nombre"] == "Beto Ramírez" and cli["repartidor"]["vehiculo"]["modelo"] == "Italika FT150" and cli["repartidor"]["vehiculo"]["placa"] == "PIN123"
    rep = c.get(f"/api/repartidores/{mid}").json()["solicitud"]
    assert rep["cliente_nombre"] == "Ana Torres" and rep["vehiculo_cliente"]["placa"] == "ABC123D" and "pin" not in rep
    malo = "0000" if pin != "0000" else "1111"
    r = c.post(f"/api/repartidores/{mid}/estado", json={"accion": "llegue", "pin": malo})
    assert r.status_code == 400 and "PIN incorrecto" in r.json()["detail"] and "Te quedan 4 intentos" in r.json()["detail"]
    assert c.post(f"/api/repartidores/{mid}/estado", json={"accion": "llegue"}).status_code == 400                    # sin PIN
    assert c.post(f"/api/repartidores/{mid}/estado", json={"accion": "llegue", "pin": pin}).status_code == 200
    assert c.get(f"/api/solicitudes/{sid}").json()["solicitud"]["estado"] == "en_sitio"


# ------------------------------------------------------------------ v13: protección contra registros masivos
REP = {"nombre": "Luis Pérez", "habilidades": ["aire_llantas"], "prestador": "repartidor", "vehiculo": VEH, "codigo": "cod-colab"}


@pytest.fixture
def reg(publico, monkeypatch):
    """Modo público con una protección de registro nueva y un reloj que controlo."""
    from app import seguridad
    t = {"v": 1000.0}
    monkeypatch.setattr(seguridad, "proteccion", seguridad.ProteccionRegistro(reloj=lambda: t["v"]))
    publico.t = t
    return publico


def _ip(n):
    return {"x-forwarded-for": f"10.0.0.{n}"}


def _resolver(c, r):
    reto = r.json()["detail"]["reto"]
    a, b = reto["pregunta"].replace("¿Cuánto es ", "").replace("?", "").split(" + ")
    return {"reto": reto["token"], "reto_respuesta": str(int(a) + int(b))}


def test_una_conexion_no_puede_registrar_muchos_repartidores(reg):
    for _ in range(5):
        assert reg.post("/api/repartidores", json=REP, headers=_ip(1)).status_code == 200
    assert reg.post("/api/repartidores", json=REP, headers=_ip(1)).status_code == 429
    assert reg.post("/api/repartidores", json=REP, headers=_ip(2)).status_code == 200            # otra conexión sí puede


def test_con_muchos_registros_se_pide_un_reto_al_azar(reg):
    for i in range(6):
        assert reg.post("/api/repartidores", json=REP, headers=_ip(i + 1)).status_code == 200
    r = reg.post("/api/repartidores", json=REP, headers=_ip(50))
    assert r.status_code == 428 and "pregunta" in r.json()["detail"]["reto"]
    # respuesta mala → otro reto; respuesta buena → pasa
    mala = reg.post("/api/repartidores", json={**REP, "reto": r.json()["detail"]["reto"]["token"], "reto_respuesta": "1"}, headers=_ip(50))
    assert mala.status_code == 428
    bueno = _resolver(reg, mala)
    assert reg.post("/api/repartidores", json={**REP, **bueno}, headers=_ip(50)).status_code == 200


def test_un_reto_resuelto_no_sirve_dos_veces_ni_vencido(reg):
    for i in range(6):
        reg.post("/api/repartidores", json=REP, headers=_ip(i + 1))
    r = reg.post("/api/repartidores", json=REP, headers=_ip(50))
    bueno = _resolver(reg, r)
    assert reg.post("/api/repartidores", json={**REP, **bueno}, headers=_ip(50)).status_code == 200
    assert reg.post("/api/repartidores", json={**REP, **bueno}, headers=_ip(51)).status_code == 428     # reutilizado
    r2 = reg.post("/api/repartidores", json=REP, headers=_ip(52))
    viejo = _resolver(reg, r2)
    reg.t["v"] += 400                                                                                     # pasan 6 min: vence
    assert reg.post("/api/repartidores", json={**REP, **viejo}, headers=_ip(52)).status_code == 428


def test_un_reto_falsificado_no_sirve(reg):
    for i in range(6):
        reg.post("/api/repartidores", json=REP, headers=_ip(i + 1))
    assert reg.post("/api/repartidores", json={**REP, "reto": "basura", "reto_respuesta": "5"}, headers=_ip(50)).status_code == 428


def test_si_el_ritmo_sigue_subiendo_el_registro_se_bloquea_solo_y_se_reabre(reg):
    codigos = 0
    for i in range(15):
        r = reg.post("/api/repartidores", json=REP, headers=_ip(i + 1))
        if r.status_code == 428:
            r = reg.post("/api/repartidores", json={**REP, **_resolver(reg, r)}, headers=_ip(i + 1))
        assert r.status_code == 200
    r = reg.post("/api/repartidores", json=REP, headers=_ip(99))
    assert r.status_code == 423 and "Demasiados registros" in r.json()["detail"]["mensaje"]
    assert reg.post("/api/talleres", json={"nombre": "T", "lat": 19.3, "lon": -99.1, "codigo": "cod-colab"}, headers=_ip(99)).status_code == 423
    reg.t["v"] += 21 * 60                                                                                 # termina el bloqueo
    assert reg.post("/api/repartidores", json=REP, headers=_ip(99)).status_code == 200


def test_muchos_codigos_fallidos_tambien_bloquean(reg):
    for i in range(30):
        reg.post("/api/repartidores", json={**REP, "codigo": "mal"}, headers=_ip(i + 1))                 # cada IP falla una vez
    assert reg.post("/api/repartidores", json=REP, headers=_ip(99)).status_code == 423


def test_el_dueno_puede_cerrar_abrir_y_desbloquear(reg):
    assert reg.post("/api/panel/registro", json={"pausado": True}).status_code == 401                    # sin sesión no
    reg.post("/api/login", json={"password": "clave-larga-123"})
    assert reg.post("/api/panel/registro", json={"pausado": True}).json()["pausado"] is True
    reg.cookies.clear()
    assert reg.post("/api/repartidores", json=REP, headers=_ip(1)).status_code == 423
    reg.post("/api/login", json={"password": "clave-larga-123"})
    # el dueño no se ve afectado por la pausa
    assert reg.post("/api/repartidores", json=REP, headers=_ip(1)).status_code == 200
    reg.post("/api/panel/registro", json={"pausado": False})
    reg.cookies.clear()
    assert reg.post("/api/repartidores", json=REP, headers=_ip(1)).status_code == 200
    from app import seguridad
    seguridad.proteccion._cerrar("prueba")
    assert reg.post("/api/repartidores", json=REP, headers=_ip(2)).status_code == 423
    reg.post("/api/login", json={"password": "clave-larga-123"})
    st = reg.post("/api/panel/registro", json={"desbloquear": True}).json()
    assert st["bloqueado"] is False and "repartidores" in reg.get("/api/panel/registro").json()


def test_hay_un_tope_de_repartidores(reg, monkeypatch):
    monkeypatch.setenv("MAX_REPARTIDORES", "2")
    monkeypatch.setenv("REGISTROS_POR_IP_HORA", "50")
    from app.main import estado as est_global
    antes = sum(1 for m in est_global.repartidores.values() if not m.get("bot"))
    monkeypatch.setenv("MAX_REPARTIDORES", str(antes + 2))
    assert reg.post("/api/repartidores", json=REP, headers=_ip(1)).status_code == 200
    assert reg.post("/api/repartidores", json=REP, headers=_ip(2)).status_code == 200
    assert reg.post("/api/repartidores", json=REP, headers=_ip(3)).status_code == 423


def test_en_uso_local_sin_contrasena_no_hay_limites_de_registro(monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("CODIGO_COLABORADORES", raising=False)
    c = TestClient(app)
    for _ in range(12):
        assert c.post("/api/repartidores", json={**REP, "codigo": ""}).status_code == 200


def test_la_pantalla_principal_tiene_el_boton_de_iniciar_sesion():
    html = open("app/static/cliente.html", encoding="utf-8").read()
    assert 'href="/repartidor"' in html and "Iniciar sesión" in html


# ------------------------------------------------------------------ v13: tiempo de llegada por calles (opcional)
import asyncio


class _FakeResp:
    def __init__(self, seg, ok=True):
        self.seg, self.ok = seg, ok

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError("error")

    def json(self):
        return {"routes": [{"summary": {"duration": self.seg}}]}


class _FakeHttp:
    def __init__(self, seg=300, ok=True):
        self.seg, self.ok, self.llamadas = seg, ok, 0

    async def post(self, *a, **k):
        self.llamadas += 1
        return _FakeResp(self.seg, self.ok)


def test_sin_clave_no_se_consulta_nada(monkeypatch):
    from app import rutas
    monkeypatch.delenv("RUTAS_API_KEY", raising=False)
    r = rutas.Rutas()
    assert r.eta(19.3, -99.1, 19.31, -99.12) is None and not r.pendientes


def test_con_clave_se_consulta_en_segundo_plano_y_se_guarda(monkeypatch):
    from app import rutas
    monkeypatch.setenv("RUTAS_API_KEY", "k")
    r, http = rutas.Rutas(), _FakeHttp(420)
    assert r.eta(19.3, -99.1, 19.31, -99.12) is None                 # la primera vez contesta la fórmula
    asyncio.run(r.procesar(http))
    assert r.eta(19.3, -99.1, 19.31, -99.12) == 420.0 and http.llamadas == 1
    assert r.eta(19.30001, -99.10001, 19.31, -99.12) == 420.0        # un movimiento mínimo reutiliza la consulta


def test_la_consulta_vence_y_respeta_el_tope_diario(monkeypatch):
    from app import rutas
    monkeypatch.setenv("RUTAS_API_KEY", "k")
    monkeypatch.setenv("RUTAS_MAX_DIA", "2")
    t = {"v": 1000.0}
    r, http = rutas.Rutas(reloj=lambda: t["v"]), _FakeHttp(100)
    for i in range(4):
        r.eta(19.3 + i * .01, -99.1, 19.5, -99.2)
        asyncio.run(r.procesar(http))
    assert http.llamadas == 2                                        # tope de 2 al día
    t["v"] += 86400
    r.eta(19.9, -99.1, 19.5, -99.2)
    asyncio.run(r.procesar(http))
    assert http.llamadas == 3                                        # al día siguiente vuelve a haber cupo


def test_si_el_servicio_falla_se_sigue_con_la_formula(monkeypatch):
    from app import rutas
    monkeypatch.setenv("RUTAS_API_KEY", "k")
    r, http = rutas.Rutas(), _FakeHttp(ok=False)
    for i in range(8):
        r.eta(19.3 + i * .01, -99.1, 19.5, -99.2)
        asyncio.run(r.procesar(http))
    assert r.eta(19.3, -99.1, 19.5, -99.2) is None and r.estado()["en_pausa"] and http.llamadas == 5


def test_el_estado_usa_el_tiempo_por_calles_cuando_lo_hay(est, monkeypatch):
    from app import rutas
    monkeypatch.setenv("RUTAS_API_KEY", "k")
    r = rutas.Rutas(reloj=lambda: 1000.0)
    monkeypatch.setattr(rutas, "rutas", r)
    m = mec(est, "R", ("paso_de_corriente",), km=(3, 0))
    s = sol(est)
    est.paso_despacho()
    est.responder_oferta(m["id"], s["id"], True)
    lat, lon = s["lat"], s["lon"]
    sin = est._pub_solicitud(est.solicitudes[s["id"]])["eta_s"]
    r.cache[rutas._clave(m["lat"], m["lon"], lat, lon)] = (123.0, 2000.0)
    assert est._pub_solicitud(est.solicitudes[s["id"]])["eta_s"] == 123.0 and sin != 123.0


# ------------------------------------------------------------------ v14: modelo de IA para el tiempo de llegada
def test_el_modelo_entrenado_carga_y_predice_algo_razonable():
    from app import ia_eta
    m = ia_eta.ModeloETA()
    assert m.activo, "falta app/modelo/eta_modelo.joblib: corre python entrenar_eta.py"
    t = 1_700_000_000                                              # una fecha cualquiera
    cerca, lejos = m.predecir(500, t, "moto"), m.predecir(5000, t, "moto")
    assert 20 <= cerca < lejos < 3 * 3600                          # más distancia, más tiempo
    assert m.predecir(3000, t, "a_pie") > m.predecir(3000, t, "moto")    # a pie tarda más que en moto


def test_sin_archivo_el_modelo_se_desactiva_sin_error(monkeypatch, tmp_path):
    from app import ia_eta
    monkeypatch.setenv("DESPACHO_MODELO", str(tmp_path / "no_existe.joblib"))
    m = ia_eta.ModeloETA()
    assert m.activo is False and m.predecir(1000, 0, "moto") is None


def test_un_archivo_danado_no_rompe_la_app(monkeypatch, tmp_path):
    from app import ia_eta
    malo = tmp_path / "malo.joblib"
    malo.write_bytes(b"esto no es un modelo")
    monkeypatch.setenv("DESPACHO_MODELO", str(malo))
    m = ia_eta.ModeloETA()
    assert m.activo is False and m.predecir(1000, 0, "moto") is None


def test_hora_y_dia_en_hora_de_mexico():
    from app import ia_eta
    # 2026-11-23 20:20 UTC es lunes 14:20 en México (UTC-6)
    import calendar
    t = calendar.timegm((2026, 11, 23, 20, 20, 0))
    hora, dia = ia_eta.hora_y_dia(t)
    assert abs(hora - 14.333) < 0.01 and dia == 0


def test_cada_viaje_hasta_el_cliente_se_guarda_para_entrenar(est):
    m = mec(est, "R", ("paso_de_corriente",), km=(2, 0))
    s = sol(est)
    est.paso_despacho()
    est.responder_oferta(m["id"], s["id"], True)
    est.r.t += 240
    est.avanzar(m["id"], "llegue", pin=est.solicitudes[s["id"]]["pin"])
    fila = est.db.execute("SELECT simulado, dist_m, vehiculo, duracion_s FROM viajes WHERE id = ?", (s["id"],)).fetchone()
    assert fila is not None and fila[0] == 0 and 500 < fila[1] < 1500 and fila[3] == 240


def test_el_estado_prefiere_el_modelo_a_la_formula_cuando_existe(est, monkeypatch):
    from app import ia_eta
    monkeypatch.delenv("RUTAS_API_KEY", raising=False)
    m = mec(est, "R", ("paso_de_corriente",), km=(3, 0))
    s = sol(est)
    est.paso_despacho()
    est.responder_oferta(m["id"], s["id"], True)
    formula = motor.eta_s(m["lat"], m["lon"], s["lat"], s["lon"], est.config["vel_kmh"])
    monkeypatch.setattr(ia_eta.modelo_eta, "predecir", lambda *a: 77.0)
    assert est._pub_solicitud(est.solicitudes[s["id"]])["eta_s"] == 77.0
    monkeypatch.setattr(ia_eta.modelo_eta, "predecir", lambda *a: None)
    assert est._pub_solicitud(est.solicitudes[s["id"]])["eta_s"] == pytest.approx(formula)


def test_el_entrenamiento_con_datos_reales_lee_la_tabla_de_viajes(tmp_path):
    import sqlite3
    import entrenar_eta
    bd = tmp_path / "x.db"
    con = sqlite3.connect(bd)
    con.execute("CREATE TABLE viajes (id TEXT PRIMARY KEY, simulado INTEGER, t REAL, dist_m REAL, vehiculo TEXT, duracion_s REAL, eta_formula_s REAL)")
    con.executemany("INSERT INTO viajes VALUES (?,?,?,?,?,?,?)", [("a", 0, 1_700_000_000, 1000, "moto", 200, 180), ("b", 1, 1_700_000_100, 900, "auto", 220, 160)])
    con.commit()
    con.close()
    assert len(entrenar_eta.desde_db(str(bd))) == 1 and len(entrenar_eta.desde_db(str(bd), con_simulados=True)) == 2
    assert len(entrenar_eta.generar_simulado(50)) == 50


# ------------------------------------------------------------------ v16: teléfono de cliente y repartidor
def test_el_telefono_se_normaliza_y_se_valida(est):
    n = est.normalizar_telefono
    assert n("55 1234-5678") == "5512345678" and n("+52 (55) 1234 5678") == "5512345678" and n("") == "" and n(None) == ""
    for malo in ("12345", "abcdefghij", "55123456789012"):
        with pytest.raises(ValueError):
            n(malo)


def test_los_telefonos_se_ven_solo_despues_de_aceptar(est):
    m = mec(est, "Luis", ("paso_de_corriente",), km=(2, 0))
    est.repartidores[m["id"]]["telefono"] = est.normalizar_telefono("55 9876 5432")
    s = sol(est)
    est.solicitudes[s["id"]]["telefono"] = est.normalizar_telefono("55 1111 2222")
    est.paso_despacho()
    vista_oferta = est.snapshot("repartidor", m["id"])["solicitud"]
    assert vista_oferta is not None and "telefono_cliente" not in vista_oferta and "1111" not in str(vista_oferta)   # en la oferta no se ve
    assert "9876" not in str(est.snapshot("cliente", s["id"]))                                  # el cliente aún no ve el del repartidor
    est.responder_oferta(m["id"], s["id"], True)
    assert est.snapshot("repartidor", m["id"])["solicitud"]["telefono_cliente"] == "5511112222"
    assert est.snapshot("cliente", s["id"])["repartidor"]["telefono"] == "5598765432"
    assert "1111" not in str(est.panel()) and "9876" not in str(est.panel())                      # el panel no los expone


def test_la_api_acepta_telefono_y_rechaza_uno_invalido(monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("CODIGO_COLABORADORES", raising=False)
    c = TestClient(app)
    base = {"nombre": "Luis Pérez", "habilidades": ["aire_llantas"], "vehiculo": VEH}
    assert c.post("/api/repartidores", json={**base, "telefono": "55 1234 5678"}).status_code == 200
    mal = c.post("/api/repartidores", json={**base, "telefono": "123"})
    assert mal.status_code == 400 and "10 dígitos" in str(mal.json()["detail"])
    la, lo = punto(0, 0)
    sol = {"lat": la, "lon": lo, "tipo": "paso_de_corriente", **AUTO}
    assert c.post("/api/solicitudes", json={**sol, "telefono": "55 1234 5678"}).status_code == 200
    assert c.post("/api/solicitudes", json={**sol, "telefono": "hola"}).status_code == 400
