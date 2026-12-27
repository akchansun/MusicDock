<?php
$platform = strtolower($_GET['platform'] ?? '');
$ua = $_SERVER['HTTP_USER_AGENT'] ?? '';

if ($platform === '' || $platform === 'mac') {
    if ($platform === 'mac' || preg_match('/Mac|Macintosh/i', $ua)) {
        header('Location: /musicdock/download/', true, 302);
        exit;
    } elseif (preg_match('/Android|Harmony|OpenHarmony/i', $ua)) {
        $platform = 'android';
    } elseif (preg_match('/Windows/i', $ua)) {
        $platform = 'windows';
    } elseif (preg_match('/Linux|X11/i', $ua)) {
        $platform = preg_match('/aarch64|arm64|ARM/i', $ua) ? 'linux-arm' : 'linux-x86';
    } else {
        header('Location: /musicdock/download/', true, 302);
        exit;
    }
}

$map = [
    'mac-intel' => 'MusicDock-1.2.6-macOS-x86_64.pkg',
    'mac-x86' => 'MusicDock-1.2.6-macOS-x86_64.pkg',
    'mac-arm' => 'MusicDock-1.2.6-macOS-arm64.pkg',
    'mac-arm64' => 'MusicDock-1.2.6-macOS-arm64.pkg',
    'windows' => 'MusicDock-1.2.6-Windows.exe',
    'win' => 'MusicDock-1.2.6-Windows.exe',
    'linux' => 'MusicDock-1.2.6-linux-x86_64.deb',
    'linux-x86' => 'MusicDock-1.2.6-linux-x86_64.deb',
    'linux-x86_64' => 'MusicDock-1.2.6-linux-x86_64.deb',
    'linux-arm' => 'MusicDock-1.2.6-linux-arm64.deb',
    'linux-arm64' => 'MusicDock-1.2.6-linux-arm64.deb',
    'android' => 'MusicDock-1.2.6.apk',
    'harmony' => 'MusicDock-1.2.6.apk',
];

$downloadNames = [
    'MusicDock-1.2.6-macOS-x86_64.pkg' => '音乐坞-1.2.6-Intel.pkg',
    'MusicDock-1.2.6-macOS-arm64.pkg' => '音乐坞-1.2.6-M芯片.pkg',
    'MusicDock-1.2.6-Windows.exe' => '音乐坞-1.2.6-Windows.exe',
    'MusicDock-1.2.6-linux-x86_64.deb' => '音乐坞-1.2.6-Linux-x86_64.deb',
    'MusicDock-1.2.6-linux-arm64.deb' => '音乐坞-1.2.6-Linux-ARM.deb',
    'MusicDock-1.2.6.apk' => '音乐坞-1.2.6.apk',
];

if (!isset($map[$platform])) {
    header('Location: /musicdock/download/', true, 302);
    exit;
}

$file = $map[$platform];
$local = __DIR__ . '/download/' . $file;
if (!is_file($local)) {
    header('Location: /musicdock/download/', true, 302);
    exit;
}

$statsFile = __DIR__ . '/data/stats.json';
$dir = __DIR__ . '/data';
if (!is_dir($dir)) {
    @mkdir($dir, 0755, true);
}
$fp = @fopen($statsFile, 'c+');
if ($fp) {
    flock($fp, LOCK_EX);
    $raw = stream_get_contents($fp);
    $data = json_decode($raw ?: '{}', true);
    if (!is_array($data)) {
        $data = [];
    }
    $data['downloads'] = (int)($data['downloads'] ?? 0) + 1;
    $data['updated_at'] = gmdate('c');
    $json = json_encode($data, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT) . "\n";
    ftruncate($fp, 0);
    rewind($fp);
    fwrite($fp, $json);
    fflush($fp);
    flock($fp, LOCK_UN);
    fclose($fp);
}

$lower = strtolower($file);
if (str_ends_with($lower, '.apk')) {
    $mime = 'application/vnd.android.package-archive';
} elseif (str_ends_with($lower, '.deb')) {
    $mime = 'application/vnd.debian.binary-package';
} elseif (str_ends_with($lower, '.pkg')) {
    $mime = 'application/octet-stream';
} else {
    $mime = 'application/octet-stream';
}

header('Content-Type: ' . $mime);
header('Content-Length: ' . filesize($local));
$shown = $downloadNames[$file] ?? $file;
header('Content-Disposition: attachment; filename="' . $file . '"; filename*=UTF-8\'\'' . rawurlencode($shown));
header('Cache-Control: no-store');
readfile($local);
