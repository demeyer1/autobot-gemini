# Pinned Google desktop ZIPs, Homebrew's Google CLI cask artifacts and the
# Cua release archive listed in its tagged SHA256SUMS. Verify Apple identities too.
require 'digest'
require 'fileutils'
require 'open3'
require 'tmpdir'

module Dependencies
  GOOGLE = 'EQHXZ8M8AV'
  CUA = 'YCK386LBJ7'
  GBASE = 'https://storage.googleapis.com/antigravity-public'
  DESKTOP = "#{GBASE}/antigravity-hub/2.33.0-4731201358004224"
  CLI = "#{GBASE}/antigravity-cli/1.5.13-5999302598852608"
  DRIVER_NAME = 'cua-driver-rs-0.53.0-darwin-universal'
  DRIVER = ["https://github.com/trycua/cua/releases/download/cua-driver-rs-v0.53.0/#{DRIVER_NAME}.tar.gz",
            'ab373f68a717e66352dbc2d994569f79b50e8f4c94857358f0ef2bc8969b292e'].freeze
  MAC = {
    'arm64' => {
      'desktop' => ["#{DESKTOP}/darwin-arm/Antigravity.zip", '6af60b91feeb35ca1792d511525863cd4ab25d8fa0dd0e231f52250a3b177dc1'],
      'cli' => ["#{CLI}/darwin-arm/cli_mac_arm64.tar.gz", '1c83e3e888b5410c44a6d8a5467f7eca0d75c4d5551c80076b7da8dc7738bd9c']
    },
    'x86_64' => {
      'desktop' => ["#{DESKTOP}/darwin-x64/Antigravity.zip", 'a2eac0950e91ae0fb463b5242e7d4cd0eeef6494f8e7ec377fc7d5ed6d59a708'],
      'cli' => ["#{CLI}/darwin-x64/cli_mac_x64.tar.gz", '04974195ddad0315834e053b1c93831ac66dc27acb6c335fff404882bd55fa99']
    }
  }.freeze

  def self.arch
    # A translated Terminal on an Apple Silicon Mac may report x86_64.
    arm, = Open3.capture2e('/usr/sbin/sysctl', '-n', 'hw.optional.arm64')
    arch = arm.strip == '1' ? 'arm64' : Open3.capture2('/usr/bin/uname', '-m').first.strip
    raise 'An Apple Silicon or Intel Mac is required.' unless MAC.key?(arch)
    arch
  end

  def self.checked(*cmd)
    raise "Command failed: #{File.basename(cmd[0])}." unless system(*cmd)
  end

  def self.fetch(spec, output)
    url, digest = spec
    checked('/usr/bin/curl', '--fail', '--silent', '--show-error', '--location',
            '--proto', '=https', '--proto-redir', '=https', '--retry', '2',
            '--connect-timeout', '20', '--max-time', '600', '--output', output, url)
    raise 'Vendor download failed SHA-256 verification.' unless Digest::SHA256.file(output).hexdigest == digest
  end

  def self.authentic(path, team, bundle = nil)
    requirement = "anchor apple generic and certificate leaf[subject.OU] = \"#{team}\""
    requirement += " and identifier \"#{bundle}\"" if bundle
    checked('/usr/bin/codesign', '--verify', '--strict', "-R=#{requirement}", path)
    checked('/usr/sbin/spctl', '--assess', '--type', 'execute', path) if bundle
    path
  end

  # Staging on the destination volume keeps a failed copy out of the final path.
  def self.deploy(source, destination, team, bundle = nil)
    parent = File.dirname(destination)
    FileUtils.mkdir_p(parent)
    Dir.mktmpdir('.autobot-gemini-', parent) do |stage|
      candidate = File.join(stage, File.basename(destination))
      checked('/usr/bin/ditto', source, candidate)
      authentic(candidate, team, bundle)
      raise "Destination already exists: #{destination}" if File.exist?(destination) || File.symlink?(destination)
      File.rename(candidate, destination)
    end
    destination
  end

  def self.app(home, name, team, bundle)
    candidates = [File.join(home, 'Applications', name), File.join('/Applications', name)]
    existing = candidates.find { |p| File.exist?(p) || File.symlink?(p) }
    return authentic(existing, team, bundle) if existing
    yield candidates.first
  end

  def self.desktop(home, arch)
    app(home, 'Antigravity.app', GOOGLE, 'com.google.antigravity') do |dest|
      puts 'Installing Google Antigravity desktop…'
      Dir.mktmpdir('autobot-gemini-') do |tmp|
        zip = File.join(tmp, 'desktop.zip')
        fetch(MAC.fetch(arch).fetch('desktop'), zip)
        checked('/usr/bin/ditto', '-x', '-k', zip, tmp)
        deploy(File.join(tmp, 'Antigravity.app'), dest, GOOGLE, 'com.google.antigravity')
      end
      dest
    end
  end

  def self.cli(home, owned_bin, arch)
    # Homebrew may expose a shell wrapper. Only execute a verified Google binary.
    # Look inside its cask instead of trusting an arbitrary command from PATH.
    candidates = [owned_bin, File.join(home, '.local', 'bin', 'agy'),
                  '/opt/homebrew/bin/agy', '/usr/local/bin/agy']
    %w[/opt/homebrew /usr/local].each do |prefix|
      candidates.concat(Dir.glob("#{prefix}/Caskroom/antigravity-cli/*/antigravity").sort.reverse)
    end
    existing = signed_cli(candidates)
    return existing if existing
    raise 'The private CLI destination is occupied by an unverified file.' if File.exist?(owned_bin) || File.symlink?(owned_bin)
    puts 'Installing Google Antigravity CLI…'
    Dir.mktmpdir('autobot-gemini-') do |tmp|
      tar = File.join(tmp, 'cli.tgz')
      fetch(MAC.fetch(arch).fetch('cli'), tar)
      checked('/usr/bin/tar', '-xzf', tar, '-C', tmp, 'antigravity')
      deploy(File.join(tmp, 'antigravity'), owned_bin, GOOGLE)
    end
  end

  def self.signed_cli(candidates)
    candidates.find do |path|
      File.file?(path) && File.executable?(path) &&
        system('/usr/bin/codesign', '--verify', '--strict', "-R=anchor apple generic and certificate leaf[subject.OU] = \"#{GOOGLE}\"", path,
               out: File::NULL, err: File::NULL)
    end
  end

  def self.driver(home)
    path = app(home, 'CuaDriver.app', CUA, 'com.trycua.driver') do |dest|
      puts 'Installing CuaDriver…'
      Dir.mktmpdir('autobot-gemini-') do |tmp|
        tar = File.join(tmp, 'driver.tgz')
        fetch(DRIVER, tar)
        relative = "#{DRIVER_NAME}/CuaDriver.app"
        checked('/usr/bin/tar', '-xzf', tar, '-C', tmp, relative)
        deploy(File.join(tmp, relative), dest, CUA, 'com.trycua.driver')
      end
    end
    File.join(path, 'Contents', 'MacOS', 'cua-driver')
  end
end
