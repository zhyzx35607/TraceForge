# Decoder retains a lease when an input record is corrupt

Release the lease both when decoding returns and when it raises.

Preserve the existing public contract and tests.
