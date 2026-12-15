import getpass
import deepx_sdk as dx

subaccount = input("Testnet subaccount address: ").strip()
private_key = getpass.getpass("Testnet private key (hidden): ").strip()

chain = dx.ChainClient(
    net="testnet",
    wait_for_finalized=False,
    private_key=private_key,
    subaccount=subaccount,
)

print("\n===== SAFE ADDRESS DIAGNOSTICS =====")
print("Subaccount length:", len(chain.subaccount or ""))
print("Subaccount prefix:", (chain.subaccount or "")[:8])
print("Perp precompile:", repr(chain.perp_precompile_address))
print("Perp precompile length:", len(chain.perp_precompile_address or ""))
print("EVM RPC configured:", bool(chain.evm_rpc_url))
print("Substrate WS configured:", bool(chain.substrate_ws))
print("Chain ID:", getattr(chain, "chain_id", None))
