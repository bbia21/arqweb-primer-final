# Objetivos del Primer Final (variante B). Se incluyen desde el Makefile de la raíz.
.PHONY: examen-test examen-e2e

# Pruebas unitarias y de contrato de notify-svc, sin red externa
examen-test:
	mkdir -p resultados
	cd cna/services/notify-svc && python -m pytest -v -p no:cacheprovider --junitxml=$(CURDIR)/resultados/junit-unit.xml

# Pruebas de punta a punta T1–T4 con docker compose (receptor falso, broker y gateway)
examen-e2e:
	bash examen/verificar.sh
