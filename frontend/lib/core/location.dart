import 'package:geolocator/geolocator.dart';

typedef Point = ({double lat, double lon});

/// Device GPS (or browser location on web). Null when off, denied or too slow.
Future<Point?> devicePoint() async {
  try {
    if (!await Geolocator.isLocationServiceEnabled()) return null;
    var permission = await Geolocator.checkPermission();
    if (permission == LocationPermission.denied) permission = await Geolocator.requestPermission();
    if (permission == LocationPermission.denied || permission == LocationPermission.deniedForever) return null;
    final p = await Geolocator.getCurrentPosition().timeout(const Duration(seconds: 10));
    return (lat: p.latitude, lon: p.longitude);
  } catch (_) {
    return null;
  }
}

/// Replaced in widget tests.
Future<Point?> Function() locate = devicePoint;
