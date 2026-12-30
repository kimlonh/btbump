"""Validator chores, written for bittensor 11.0.2 and valid on it."""

import bittensor as bt

NETUID = 1


def show_limits(sub: bt.Subtensor) -> None:
    print("immunity", sub.hyperparameters.immunity_period(NETUID))
    print("tx rate limit", sub.chain.tx_rate_limit(netuid=NETUID))
    for subnet in sub.subnets.all():
        print(subnet.netuid, subnet.tempo, subnet.burn)


def register(sub: bt.Subtensor, wallet: bt.Wallet) -> None:
    sub.execute(bt.BurnedRegister(netuid=NETUID), wallet).raise_for_failure()


def push_weights(sub: bt.Subtensor, wallet: bt.Wallet, uids: list[int], weights: list[float]) -> None:
    intent = bt.SetWeights(netuid=NETUID, uids=uids, weights=weights)
    sub.execute(intent, wallet).raise_for_failure()


def rotate_coldkey(sub: bt.Subtensor, wallet: bt.Wallet, new_coldkey: str) -> None:
    sub.execute(bt.AnnounceColdkeySwap(new_coldkey_ss58=new_coldkey), wallet).raise_for_failure()


if __name__ == "__main__":
    with bt.Subtensor("test") as client:
        show_limits(client)
