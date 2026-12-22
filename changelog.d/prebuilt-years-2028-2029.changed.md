Each deployment now prepares current-law results and year files for 2028 and
2029 as well, so US reports for 2028 and 2029 and UK reports for 2029 read
files prepared at deployment instead of calculating them. The US precompute
builds 2026, 2027, 2025, 2028 and 2029, in that order (100 state-group
baselines and 105 national files in API v2's cache), and the UK builds 2026
to 2029. Release validation no longer reads the counts in the US worker's
cache report: it compares only the cache manifest digest with the one the
deployment built, as for the UK worker. The v2 version manifest's new entries
hold no cache (`"cache": null`), because the manifest readers already released
accept only a US cache of three years.
