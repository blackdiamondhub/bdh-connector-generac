from bdh_sdk import PluginSpec

from generac.connector.contract import BASE, GENERAC_GENERATOR, ID, SETTINGS

# A monitor-only connector for a Generac standby generator, read from the
# Generac Mobile Link cloud (plan §1-§2). No pages, so it runs headless. It
# never controls the generator: execute refuses every command and the client
# refuses any request that isn't one of four reviewed GETs.
spec = PluginSpec(
    id="generac",
    app="generac",
    headless=True,
    startup="generac.connector.worker.start",
    connector="generac.connector.execute",
    appliance_types=(BASE, ID),
    extensions=(GENERAC_GENERATOR,),
    sources=("self",),
    api_version=2,
    permissions=("appliances.register", "appliances.report", "notify.phone"),
    settings=SETTINGS,
    network="outbound",
    lifecycle="always",
    memory_mb=96,
)
