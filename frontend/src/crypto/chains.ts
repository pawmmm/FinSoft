// Display names of the chains recorded on crypto movements and wallet addresses.
const CHAINS: Record<string, string> = {
  "binance-smart-chain": "BNB Chain",
  bitcoin_cash: "Bitcoin Cash",
  "manta-pacific": "Manta Pacific",
  zksync: "zkSync",
  opbnb: "opBNB",
  thorchain: "THORChain",
  deso: "DeSo",
  fio: "FIO",
  eos: "EOS",
  kin: "KIN",
  cosmos: "Cosmos Hub",
  digibyte: "DigiByte",
};

export const chainName = (chain: string | null | undefined) =>
  !chain
    ? "No chain"
    : (CHAINS[chain] ??
      chain.charAt(0).toUpperCase() + chain.slice(1).replace(/[-_]/g, " "));
