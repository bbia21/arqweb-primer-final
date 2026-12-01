"""Convierte los reportes JUnit en resultados/verificacion.json: un objeto por requisito R1–R5."""
import json
import sys
import xml.etree.ElementTree as ET

REQUISITOS = {
    "R1": ["test_t1_api_de_suscripciones_por_el_gateway"],
    "R2": ["test_t1_firma_hmac_valida_y_firma_alterada_se_detecta"],
    "R3": ["test_t2_500_500_200_son_tres_intentos_y_queda_delivered",
           "test_t3_un_4xx_no_se_reintenta_y_va_a_la_dlq",
           "test_t3_un_suscriptor_lento_no_demora_a_los_demas"],
    "R4": ["test_t4_reinicio_con_reintento_pendiente_completa_sin_duplicar"],
    "R5": ["test_r5_metricas_y_logs_con_event_id_y_subscription_id"],
}


def main(paths):
    estado = {}
    for path in paths:
        try:
            root = ET.parse(path).getroot()
        except (OSError, ET.ParseError):
            continue
        for case in root.iter("testcase"):
            falla = case.find("failure") is not None or case.find("error") is not None
            omitida = case.find("skipped") is not None
            estado[case.get("name")] = "falla" if falla or omitida else "pasa"
    salida = []
    for rid, tests in REQUISITOS.items():
        res = [estado.get(t, "no ejecutada") for t in tests]
        ok = all(r == "pasa" for r in res)
        salida.append({"id": rid, "resultado": "pasa" if ok else "falla",
                       "detalle": "; ".join(f"{t}: {r}" for t, r in zip(tests, res))})
    json.dump(salida, sys.stdout, ensure_ascii=False, indent=2)
    return 0 if all(o["resultado"] == "pasa" for o in salida) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
