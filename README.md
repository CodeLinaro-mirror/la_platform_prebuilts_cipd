This directory contains prebuilt binaries of
[CIPD](https://chromium.googlesource.com/infra/luci/luci-go/+/main/cipd/README.md)
which are used by Soong.

## Updating Prebuilts

Run `pull.py` to update CIPD prebuilts:

```bash
# Interactively select from recent infra.git commits
./pull.py

# Or specify a target infra.git revision directly
./pull.py <git_revision>
```

The script will:

1.  Fetch recent `infra.git` commits which rolled `luci-go`.
2.  Validate that prebuilt packages exist for `linux-amd64` and `mac-amd64` via
    `cipd resolve` (advancing towards HEAD if prebuilts are missing). This is
    useful in case the roll CL failed the build for some reason on one of the
    affected platforms.
3.  Print a gitiles changelog of commits in `luci-go` that modified the `cipd/`
    directory for CL description copypasta.
4.  Update `cipd_client.ensure`, run `cipd ensure-file-resolve`, and `cipd
    export` to update the versions and binaries.
