"""Granja sin Claude: Vigilante, Cierre diario y Radar como flujos de GitHub Actions (Kevin, «Migra y apaga»).

Cada flujo lee su modo en `config/granja-sin-claude.yml` (`interruptor`). En ensayo nada escribe ni relanza: todo efecto
pasa por `efectos.Efectos`, que en ensayo sólo anota lo que haría (con el diff de cada archivo).
"""
