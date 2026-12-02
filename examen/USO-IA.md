# Uso de asistentes de IA


- **Herramienta:** Claude (Anthropic).
- **Para qué se usó:** generar código de notify-svc, de las pruebas,
  del ADR y del contrato; ayudó a solucionar ciertos errores que tuve a lo largo del proyecto,
  ayudó a redactar mejor cosas. También se usó para revisar el repositorio antes de la entrega
  y corregir lo que señaló (aislamiento por suscriptor, historial de intentos con redrive, prueba de
  firma alterada contra el receptor, documentación).
- **Cómo se verificó lo generado:**
  - Pruebas unitarias y de contrato (`make examen-test`) y de punta a punta (`make examen-e2e`) en el CI.
  - Revisión y corrección manual del ADR, el contrato y el diagrama contra el código. Si bien hace una base sólida, se modifica siempre lo generado de acuerdo a los resultados
  - Ejecución en la VM y evidencia E1 (capturas y mediciones propias).
  - Despliegue en las VMs, commits y corrección de errores durante la integración hechos por mí.
