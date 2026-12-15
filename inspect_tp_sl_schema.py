from pprint import pprint
from maker_bot import connect_chain

chain = None

try:
    print("Connecting to DeepX TESTNET for READ-ONLY metadata...")
    chain = connect_chain()

    runtime = chain._get_ticket_runtime()
    async_client = runtime._client
    encoder = async_client._components.encoder
    substrate = encoder.snapshot.substrate

    print("\n=== PerpMarket.update_tp_sl metadata ===")
    call = substrate.get_metadata_call_function(
        "PerpMarket",
        "update_tp_sl",
    )
    pprint(call, width=110, sort_dicts=False)

    print("\n=== Relevant registered type definitions ===")
    registry = substrate.get_type_registry(max_recursion=12)

    if isinstance(registry, dict):
        for key, value in registry.items():
            if any(word in str(key).lower() for word in (
                "position", "conditional", "tp", "sl", "action"
            )):
                print(f"\n--- {key} ---")
                pprint(value, width=110, sort_dicts=False)
    else:
        pprint(registry, width=110, sort_dicts=False)

finally:
    if chain is not None:
        chain.close()
    print("\nREAD-ONLY INSPECTION FINISHED.")
