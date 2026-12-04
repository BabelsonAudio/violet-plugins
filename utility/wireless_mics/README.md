# Wireless Mics

Battery, RF and mute of every wireless pack, next to the dMix128 channel it feeds, on any panel or phone.
A pack running low turns amber; under 15 minutes (or 10 %) it turns red and Show Guard alerts in Setup,
on the crew page and by Telegram.

| Settings › Receivers | Models | How it talks |
|---|---|---|
| `shure` | ULX-D, QLX-D, SLX-D, Axient Digital | TCP 2202 |
| `sennheiser` | EW-DX, Digital 6000 | SSC, UDP 45 |
| `g4` | ew G4 | UDP 53212 |

One receiver per line: brand, address, then receiver channel = dMix128 channel.

    shure 192.168.1.50 1=5 2=6
    sennheiser 192.168.1.60 1=7
    g4 192.168.1.70 1=8

Turn network control on at the receiver. The receivers must be on this Mac's network.
