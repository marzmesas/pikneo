# Homebrew formula for pikneo, the terminal client of Pikneo (not the daemon),
# installed as `pikneo` with `pik` as a second name.
#
# Release-time steps, once the tag exists (it does not yet, so the checksum
# below is a placeholder and `brew install` will fail on it until replaced):
#   1. bump the version in the URL to the new tag
#   2. curl -fsSL https://github.com/marzmesas/pikneo/archive/refs/tags/vX.Y.Z.tar.gz | shasum -a 256
#   3. paste that hash into `sha256`
#
# python@3.12 rather than uses_from_macos "python": macOS ships no usable
# python3 of its own (only a Command Line Tools stub of an older version), and
# pikneo needs 3.10 or newer. The shebang is rewritten to the Homebrew interpreter.
class Pikneo < Formula
  desc "Terminal readout of the Pikneo power and cost monitor"
  homepage "https://github.com/marzmesas/pikneo"
  url "https://github.com/marzmesas/pikneo/archive/refs/tags/v0.2.0.tar.gz"
  sha256 "0000000000000000000000000000000000000000000000000000000000000000" # PLACEHOLDER, see above
  license "MIT"

  depends_on "python@3.12"

  def install
    rewrite_shebang Language::Python.rewrite_python_shebang(Formula["python@3.12"].opt_bin/"python3.12"), "pik"
    bin.install "pik" => "pikneo"
    bin.install_symlink "pikneo" => "pik"
  end

  test do
    assert_match "usage: pikneo", shell_output("#{bin}/pikneo --help")
    assert_match "usage: pikneo", shell_output("#{bin}/pik --help")
  end
end
