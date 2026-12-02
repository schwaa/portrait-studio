# Portrait Studio

The standalone Studio Connection screen checks an Imagination Studio installation and lists its Slate films. It does not upload media, change films, or start renders. It needs Python 3.12+ and no third-party packages.

## Project documentation

- [Product design](docs/design.md): character and episode workflows, UI scope, and milestones.
- [Architecture](docs/architecture.md): deployment, provider boundaries, configuration, and casting.
- [Person package contract](docs/person-package.md): the versioned folder format and copy semantics.

## Run locally

```sh
python3 -m venv venv
cp config.example.toml config.toml
```

Set `studio.url` in `config.toml` to your Imagination Studio base address. Choose the mode that matches your installation:

- **Trusted private LAN, no key:** set `studio.auth = "none"`. Plain HTTP works, and Portrait Studio never reads or sends an access key in this mode. Only use it when access to your Studio is restricted to a network you trust.
- **Key required (default):** leave `studio.auth = "required"` and supply `IMAGINATION_STUDIO_ACCESS_KEY` through the process environment or secret manager. Get the key from **Imagination Studio → Settings → Access key**. Use HTTPS or an encrypted tunnel forwarding to a loopback IP; Portrait Studio does not send the key over remote plain HTTP. It also checks that the remote Studio actually requires the key.

Neither Hermes nor ImageBot is required.

```sh
venv/bin/python portrait_studio.py
```

Open <http://127.0.0.1:8091/> and select **Test connection**. Restart Portrait Studio after changing the config or key. Pass `--config` to read a different file. The Portrait Studio screen itself is local-only; it is not yet configured for remote phone access.

Run the offline connection tests: `venv/bin/python -m unittest discover -s tests -v`.
