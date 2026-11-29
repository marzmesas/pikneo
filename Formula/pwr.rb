# Homebrew formula for pwr, the terminal client of powermon (not the daemon).
#
# Release-time steps, once the tag exists (it does not yet, so the checksum
# below is a placeholder and `brew install` will fail on it until replaced):
#   1. bump the version in the URL to the new tag
#   2. curl -fsSL https://github.com/marzmesas/powermon/archive/refs/tags/vX.Y.Z.tar.gz | shasum -a 256
#   3. paste that hash into `sha256`
#
# python@3.12 rather than uses_from_macos "python": macOS ships no usable
# python3 of its own (only a Command Line Tools stub of an older version), and
# pwr needs 3.10 or newer. The shebang is rewritten to the Homebrew interpreter.
class Pwr < Formula
  desc "Terminal readout of the powermon power and cost monitor"
  homepage "https://github.com/marzmesas/powermon"
  url "https://github.com/marzmesas/powermon/archive/refs/tags/v0.2.0.tar.gz"
  sha256 "0000000000000000000000000000000000000000000000000000000000000000" # PLACEHOLDER, see above
  license "MIT"

  depends_on "python@3.12"

  def install
    rewrite_shebang Language::Python.rewrite_python_shebang(Formula["python@3.12"].opt_bin/"python3.12"), "pwr"
    bin.install "pwr"
  end

  test do
    assert_match "powermon", shell_output("#{bin}/pwr --help")
  end
end
