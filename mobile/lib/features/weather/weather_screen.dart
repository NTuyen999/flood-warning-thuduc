import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:intl/intl.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../../core/widgets.dart';
import '../../data/models/forecast.dart';
import '../../data/services/api.dart';
import 'uiverse_weather_card.dart';

class WeatherPlace {
  final String id;
  final String name;
  final double lat;
  final double lon;

  const WeatherPlace(this.id, this.name, this.lat, this.lon);
}

const kThuDucWeatherPlaces = <WeatherPlace>[
  WeatherPlace('thuduc_center', 'TP Thủ Đức (Trung tâm)', 10.8500, 106.7700),
  WeatherPlace('kha_van_can', 'Kha Vạn Cân · Linh Tây', 10.8495, 106.7540),
  WeatherPlace('to_ngoc_van', 'Tô Ngọc Vân · Linh Đông', 10.8630, 106.7430),
  WeatherPlace('vo_van_ngan', 'Võ Văn Ngân · Bình Thọ', 10.8511, 106.7578),
  WeatherPlace('thao_dien', 'Quốc Hương · Thảo Điền', 10.8030, 106.7330),
  WeatherPlace('pham_van_dong', 'Phạm Văn Đồng · Hiệp Bình Chánh', 10.8535, 106.7514),
  WeatherPlace('long_thanh_my', 'Vinhomes · Long Thạnh Mỹ', 10.8415, 106.8350),
];

final _hmFmt = DateFormat('HH:mm dd/MM');

/// Dedicated Weather tab so users can follow current weather, pick places, and share GPS location.
class WeatherTab extends StatefulWidget {
  const WeatherTab({super.key});

  @override
  State<WeatherTab> createState() => _WeatherTabState();
}

class _WeatherTabState extends State<WeatherTab> {
  static const _kLatKey = 'weather_lat';
  static const _kLonKey = 'weather_lon';
  static const _kLabelKey = 'weather_label';
  static const _kUseGpsKey = 'weather_use_gps';

  Weather? _weather;
  String? _error;
  bool _loading = true;
  bool _useGps = true;
  double _lat = kThuDucWeatherPlaces.first.lat;
  double _lon = kThuDucWeatherPlaces.first.lon;
  String _locationLabel = kThuDucWeatherPlaces.first.name;

  @override
  void initState() {
    super.initState();
    _initLocationAndLoad();
  }

  Future<void> _initLocationAndLoad() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final savedLat = prefs.getDouble(_kLatKey);
      final savedLon = prefs.getDouble(_kLonKey);
      final savedLabel = prefs.getString(_kLabelKey);
      final useGps = prefs.getBool(_kUseGpsKey) ?? true;
      if (savedLat != null && savedLon != null && savedLabel != null) {
        _lat = savedLat;
        _lon = savedLon;
        _locationLabel = savedLabel;
      }
      _useGps = useGps;
    } catch (_) {}

    // Show saved/default location weather immediately instead of blocking UI on GPS fix.
    await _loadWeather();

    if (_useGps && mounted) {
      final gps = await currentLocation();
      if (gps != null && mounted) {
        final moved = (gps.latitude - _lat).abs() > 0.002 || (gps.longitude - _lon).abs() > 0.002;
        _lat = gps.latitude;
        _lon = gps.longitude;
        _locationLabel = 'Vị trí hiện tại (GPS)';
        await _saveSelectedLocation(_lat, _lon, _locationLabel, true);
        if (moved || _weather == null) {
          await _loadWeather();
        } else if (mounted) {
          setState(() {});
        }
      }
    }
  }

  Future<void> _saveSelectedLocation(double lat, double lon, String label, bool useGps) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setDouble(_kLatKey, lat);
      await prefs.setDouble(_kLonKey, lon);
      await prefs.setString(_kLabelKey, label);
      await prefs.setBool(_kUseGpsKey, useGps);
    } catch (_) {}
  }

  Future<void> _loadWeather() async {
    if (mounted) setState(() => _loading = true);
    try {
      final w = await api.getWeather(lat: _lat, lon: _lon, locationName: _locationLabel);
      if (!mounted) return;
      setState(() {
        _weather = w;
        _error = null;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() => _error = '$e');
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _toggleShareGps(bool enabled) async {
    setState(() => _useGps = enabled);
    if (enabled) {
      final gps = await currentLocation();
      if (!mounted) return;
      if (gps == null) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('Chưa lấy được GPS — giữ nguyên vị trí đã lưu gần nhất.'),
          ),
        );
        setState(() => _useGps = false);
        await _saveSelectedLocation(_lat, _lon, _locationLabel, false);
        return;
      }
      setState(() {
        _lat = gps.latitude;
        _lon = gps.longitude;
        _locationLabel = 'Vị trí hiện tại (GPS)';
      });
      await _saveSelectedLocation(_lat, _lon, _locationLabel, true);
      await _loadWeather();
    } else {
      await _saveSelectedLocation(_lat, _lon, _locationLabel, false);
    }
  }

  Future<void> _selectPlace(WeatherPlace place) async {
    setState(() {
      _useGps = false;
      _lat = place.lat;
      _lon = place.lon;
      _locationLabel = place.name;
    });
    await _saveSelectedLocation(_lat, _lon, _locationLabel, false);
    await _loadWeather();
  }

  void _openPlacePicker() {
    showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      builder: (sheet) => SafeArea(
        child: ListView(
          shrinkWrap: true,
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 20),
          children: [
            Text('Chọn địa điểm theo dõi thời tiết',
                style: Theme.of(sheet).textTheme.titleMedium),
            const SizedBox(height: 8),
            ListTile(
              leading: const Icon(Icons.my_location, color: Colors.blue),
              title: const Text('Dùng vị trí GPS hiện tại'),
              subtitle: const Text('Tự động cập nhật theo vị trí đang đứng'),
              trailing: _useGps ? const Icon(Icons.check, color: Colors.blue) : null,
              onTap: () {
                Navigator.pop(sheet);
                _toggleShareGps(true);
              },
            ),
            const Divider(),
            for (final place in kThuDucWeatherPlaces)
              ListTile(
                leading: const Icon(Icons.place_outlined),
                title: Text(place.name),
                subtitle: Text('${place.lat.toStringAsFixed(4)}, ${place.lon.toStringAsFixed(4)}'),
                trailing: (!_useGps && _locationLabel == place.name)
                    ? const Icon(Icons.check, color: Colors.blue)
                    : null,
                onTap: () {
                  Navigator.pop(sheet);
                  _selectPlace(place);
                },
              ),
          ],
        ),
      ),
    );
  }

  Future<void> _shareLocationAndWeather() async {
    final w = _weather;
    final mapLink = 'https://maps.google.com/?q=${_lat.toStringAsFixed(5)},${_lon.toStringAsFixed(5)}';
    final msg = w == null
        ? 'Vị trí: $_locationLabel ($mapLink)'
        : 'Thời tiết tại $_locationLabel: ${w.temperature.toStringAsFixed(1)}°C, '
            'Độ ẩm ${w.humidity.round()}%, Gió ${w.windSpeed.toStringAsFixed(1)} km/h, '
            'Mưa ${w.precipitation.toStringAsFixed(1)} mm/h. Vị trí: $mapLink';
    await Clipboard.setData(ClipboardData(text: msg));
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Đã sao chép vị trí & thời tiết để chia sẻ')),
    );
  }

  @override
  Widget build(BuildContext context) {
    final w = _weather;
    final text = Theme.of(context).textTheme;

    if (_loading && w == null) {
      return const Center(child: CircularProgressIndicator());
    }
    if (w == null) {
      return ErrorRetry(_error ?? 'Chưa có dữ liệu thời tiết', _loadWeather);
    }

    final advisory = w.precipitation >= 15
        ? 'Mưa lớn: theo dõi sát các tuyến trũng Kha Vạn Cân, Tô Ngọc Vân, Quốc Hương.'
        : w.precipitation > 0.2
            ? 'Đang có mưa nhẹ: chú ý điểm ứ nước ở khu vực cao độ thấp.'
            : 'Hiện tại khô ráo, thích hợp di chuyển qua các tuyến đường Thủ Đức.';

    return RefreshIndicator(
      onRefresh: _loadWeather,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(16, 12, 16, 28),
        children: [
          // Location controls row: Place picker + Share location
          Card(
            child: Padding(
              padding: const EdgeInsets.all(12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      const Icon(Icons.location_on_outlined, color: Colors.blue),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(_locationLabel, style: text.titleSmall),
                            Text(
                              '${_lat.toStringAsFixed(4)}, ${_lon.toStringAsFixed(4)}',
                              style: text.bodySmall,
                            ),
                          ],
                        ),
                      ),
                      FilledButton.tonalIcon(
                        onPressed: _openPlacePicker,
                        icon: const Icon(Icons.edit_location_alt, size: 18),
                        label: const Text('Chọn địa điểm'),
                      ),
                    ],
                  ),
                  const Divider(height: 16),
                  Row(
                    children: [
                      Expanded(
                        child: SwitchListTile(
                          contentPadding: EdgeInsets.zero,
                          dense: true,
                          title: const Text('Dùng vị trí hiện tại (GPS)'),
                          subtitle: const Text('Mặc định dùng GPS hoặc vị trí đã lưu gần nhất'),
                          value: _useGps,
                          onChanged: _toggleShareGps,
                        ),
                      ),
                      IconButton.outlined(
                        tooltip: 'Chia sẻ vị trí',
                        onPressed: _shareLocationAndWeather,
                        icon: const Icon(Icons.share_location),
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ),

          const SizedBox(height: 14),
          UiverseWeatherCard(
            weather: w,
            locationLabel: _locationLabel,
          ),
          const SizedBox(height: 16),

          Card(
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      const Icon(Icons.schedule, size: 18),
                      const SizedBox(width: 6),
                      Expanded(
                        child: Text(
                          'Theo dõi hiện giờ · cập nhật ${_hmFmt.format(w.observedAt)}',
                          style: text.titleSmall,
                        ),
                      ),
                      TextButton.icon(
                        onPressed: _loading ? null : _loadWeather,
                        icon: const Icon(Icons.refresh, size: 18),
                        label: const Text('Làm mới'),
                      ),
                    ],
                  ),
                  const SizedBox(height: 6),
                  Text(advisory, style: text.bodyMedium),
                  const SizedBox(height: 10),
                  Wrap(
                    spacing: 8,
                    runSpacing: 6,
                    children: [
                      Pill(Icons.cloud_outlined, 'Mây: ${w.cloudCover.round()}%', Colors.blueGrey),
                      Pill(Icons.water_drop_outlined,
                          'Mưa: ${w.precipitation.toStringAsFixed(1)} mm/h', Colors.blue),
                      Pill(Icons.thermostat,
                          'Cảm giác: ${w.realFeel.toStringAsFixed(1)}°C', Colors.deepOrange),
                    ],
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}
