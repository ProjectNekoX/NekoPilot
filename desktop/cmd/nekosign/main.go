package main

import (
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"flag"
	"fmt"
	"os"
	"strings"
)

func decodeKeyBytes(raw string) ([]byte, error) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return nil, errors.New("empty key")
	}
	if b, err := hex.DecodeString(s); err == nil && (len(b) == ed25519.SeedSize || len(b) == ed25519.PrivateKeySize || len(b) == ed25519.PublicKeySize) {
		return b, nil
	}
	if b, err := base64.StdEncoding.DecodeString(s); err == nil && (len(b) == ed25519.SeedSize || len(b) == ed25519.PrivateKeySize || len(b) == ed25519.PublicKeySize) {
		return b, nil
	}
	return nil, errors.New("unsupported key format (expected hex or base64 Ed25519 key)")
}

func decodePrivateKey(raw string) (ed25519.PrivateKey, error) {
	b, err := decodeKeyBytes(raw)
	if err != nil {
		return nil, err
	}
	switch len(b) {
	case ed25519.SeedSize:
		return ed25519.NewKeyFromSeed(b), nil
	case ed25519.PrivateKeySize:
		return ed25519.PrivateKey(b), nil
	default:
		return nil, fmt.Errorf("invalid Ed25519 private key length: %d", len(b))
	}
}

func decodePublicKey(raw string) (ed25519.PublicKey, error) {
	b, err := decodeKeyBytes(raw)
	if err != nil {
		return nil, err
	}
	if len(b) != ed25519.PublicKeySize {
		return nil, fmt.Errorf("invalid Ed25519 public key length: %d", len(b))
	}
	return ed25519.PublicKey(b), nil
}

func decodeSignature(raw string) ([]byte, error) {
	s := strings.TrimSpace(raw)
	if b, err := hex.DecodeString(s); err == nil && len(b) == ed25519.SignatureSize {
		return b, nil
	}
	if b, err := base64.StdEncoding.DecodeString(s); err == nil && len(b) == ed25519.SignatureSize {
		return b, nil
	}
	return nil, errors.New("invalid Ed25519 signature (expected 64-byte hex or base64)")
}

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "Usage: nekosign <keygen|check-pair|sign|verify> [flags]")
		os.Exit(2)
	}

	switch os.Args[1] {
	case "keygen":
		pub, priv, err := ed25519.GenerateKey(rand.Reader)
		if err != nil {
			fmt.Fprintf(os.Stderr, "keygen error: %v\n", err)
			os.Exit(1)
		}
		fmt.Printf("NEKOPILOT_RELEASE_ED25519_KEY=%s\n", hex.EncodeToString(priv.Seed()))
		fmt.Printf("NEKOPILOT_RELEASE_ED25519_PUB=%s\n", hex.EncodeToString(pub))

	case "check-pair":
		fs := flag.NewFlagSet("check-pair", flag.ExitOnError)
		keyEnv := fs.String("key-env", "NEKOPILOT_RELEASE_ED25519_KEY", "env var holding hex/base64 Ed25519 private key or seed")
		pubHex := fs.String("pub", "", "hex/base64 Ed25519 public key (falls back to NEKOPILOT_RELEASE_ED25519_PUB)")
		_ = fs.Parse(os.Args[2:])

		priv, err := decodePrivateKey(os.Getenv(*keyEnv))
		if err != nil {
			fmt.Fprintf(os.Stderr, "check-pair: invalid private key from %s: %v\n", *keyEnv, err)
			os.Exit(1)
		}
		pubRaw := strings.TrimSpace(*pubHex)
		if pubRaw == "" {
			pubRaw = os.Getenv("NEKOPILOT_RELEASE_ED25519_PUB")
		}
		pub, err := decodePublicKey(pubRaw)
		if err != nil {
			fmt.Fprintf(os.Stderr, "check-pair: invalid public key: %v\n", err)
			os.Exit(1)
		}
		derived := priv.Public().(ed25519.PublicKey)
		if !bytes.Equal(derived, pub) {
			fmt.Fprintf(
				os.Stderr,
				"check-pair: KEY PAIR MISMATCH (private key derives %s, but public key is %s)\n",
				hex.EncodeToString(derived),
				hex.EncodeToString(pub),
			)
			os.Exit(1)
		}
		fmt.Printf("Key pair OK (pub=%s)\n", hex.EncodeToString(derived))

	case "sign":
		fs := flag.NewFlagSet("sign", flag.ExitOnError)
		inPath := fs.String("in", "", "input file to sign (e.g. SHA256SUMS.txt)")
		outPath := fs.String("out", "", "output signature file (default: <in>.sig)")
		keyEnv := fs.String("key-env", "NEKOPILOT_RELEASE_ED25519_KEY", "env var holding hex/base64 Ed25519 private key or seed")
		_ = fs.Parse(os.Args[2:])

		if strings.TrimSpace(*inPath) == "" {
			fmt.Fprintln(os.Stderr, "sign: -in is required")
			os.Exit(2)
		}
		priv, err := decodePrivateKey(os.Getenv(*keyEnv))
		if err != nil {
			fmt.Fprintf(os.Stderr, "sign: invalid private key from %s: %v\n", *keyEnv, err)
			os.Exit(1)
		}
		data, err := os.ReadFile(*inPath)
		if err != nil {
			fmt.Fprintf(os.Stderr, "sign: read %s: %v\n", *inPath, err)
			os.Exit(1)
		}
		sig := ed25519.Sign(priv, data)
		dest := strings.TrimSpace(*outPath)
		if dest == "" {
			dest = *inPath + ".sig"
		}
		if err := os.WriteFile(dest, []byte(hex.EncodeToString(sig)+"\n"), 0o644); err != nil {
			fmt.Fprintf(os.Stderr, "sign: write %s: %v\n", dest, err)
			os.Exit(1)
		}
		pub := priv.Public().(ed25519.PublicKey)
		fmt.Printf("Signed %s -> %s (pub=%s)\n", *inPath, dest, hex.EncodeToString(pub))

	case "verify":
		fs := flag.NewFlagSet("verify", flag.ExitOnError)
		inPath := fs.String("in", "", "input file to verify")
		sigPath := fs.String("sig", "", "signature file (default: <in>.sig)")
		pubHex := fs.String("pub", "", "hex/base64 Ed25519 public key (falls back to NEKOPILOT_RELEASE_ED25519_PUB)")
		_ = fs.Parse(os.Args[2:])

		if strings.TrimSpace(*inPath) == "" {
			fmt.Fprintln(os.Stderr, "verify: -in is required")
			os.Exit(2)
		}
		pubRaw := strings.TrimSpace(*pubHex)
		if pubRaw == "" {
			pubRaw = os.Getenv("NEKOPILOT_RELEASE_ED25519_PUB")
		}
		pub, err := decodePublicKey(pubRaw)
		if err != nil {
			fmt.Fprintf(os.Stderr, "verify: invalid public key: %v\n", err)
			os.Exit(1)
		}
		sp := strings.TrimSpace(*sigPath)
		if sp == "" {
			sp = *inPath + ".sig"
		}
		data, err := os.ReadFile(*inPath)
		if err != nil {
			fmt.Fprintf(os.Stderr, "verify: read %s: %v\n", *inPath, err)
			os.Exit(1)
		}
		sigRaw, err := os.ReadFile(sp)
		if err != nil {
			fmt.Fprintf(os.Stderr, "verify: read %s: %v\n", sp, err)
			os.Exit(1)
		}
		sig, err := decodeSignature(string(sigRaw))
		if err != nil {
			fmt.Fprintf(os.Stderr, "verify: %v\n", err)
			os.Exit(1)
		}
		if !ed25519.Verify(pub, data, sig) {
			fmt.Fprintln(os.Stderr, "verify: SIGNATURE MISMATCH")
			os.Exit(1)
		}
		fmt.Println("Signature OK")

	default:
		fmt.Fprintf(os.Stderr, "unknown subcommand %q (expected keygen, sign, or verify)\n", os.Args[1])
		os.Exit(2)
	}
}
