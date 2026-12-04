import 'package:flutter/material.dart';

import '../../core/risk_colors.dart';
import '../../data/models/road_segment.dart';
import '../route/route_screen.dart';

/// Road list tab: searchable and sortable by ML risk score (0-100) or flood reports.
class SegmentsTab extends StatefulWidget {
  final RiskMap map;
  final void Function(RoadSegment) onTap;

  const SegmentsTab({super.key, required this.map, required this.onTap});

  @override
  State<SegmentsTab> createState() => _SegmentsTabState();
}

class _SegmentsTabState extends State<SegmentsTab> {
  String _query = '';
  bool _sortByRisk = true;

  @override
  Widget build(BuildContext context) {
    final shown = widget.map.segments
        .where((s) => s.name.toLowerCase().contains(_query.toLowerCase()))
        .toList()
      ..sort((a, b) {
        if (_sortByRisk) {
          final cmp = b.effectiveScore.compareTo(a.effectiveScore);
          if (cmp != 0) return cmp;
        }
        return b.floodedReports.compareTo(a.floodedReports);
      });
    return Column(children: [
      Padding(
        padding: const EdgeInsets.fromLTRB(12, 8, 12, 4),
        child: SearchBar(
          hintText: 'Tìm tên đường',
          leading: const Icon(Icons.search),
          elevation: const WidgetStatePropertyAll(0),
          onChanged: (q) => setState(() => _query = q.trim()),
        ),
      ),
      Padding(
        padding: const EdgeInsets.fromLTRB(12, 4, 12, 4),
        child: SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          child: Row(
            children: [
              ChoiceChip(
                label: const Text('Nguy cơ cao nhất'),
                selected: _sortByRisk,
                onSelected: (_) => setState(() => _sortByRisk = true),
              ),
              const SizedBox(width: 6),
              ChoiceChip(
                label: const Text('Báo cáo ngập'),
                selected: !_sortByRisk,
                onSelected: (_) => setState(() => _sortByRisk = false),
              ),
              const SizedBox(width: 8),
              FilledButton.tonalIcon(
                onPressed: () => Navigator.push(
                  context,
                  MaterialPageRoute<void>(builder: (_) => const RouteScreen()),
                ),
                icon: const Icon(Icons.navigation, size: 18),
                label: const Text('Gợi ý đường đi'),
              ),
            ],
          ),
        ),
      ),
      Expanded(
        child: shown.isEmpty
            ? const Center(child: Text('Không có đường nào khớp.'))
            : ListView.builder(
                itemCount: shown.length,
                itemBuilder: (context, i) {
                  final s = shown[i];
                  final color = riskColor(s.level);
                  final scoreVal = s.effectiveScore.round();
                  final reasonPreview = s.riskReasons.isNotEmpty
                      ? s.riskReasons.first
                      : (s.elevMinM != null ? 'Cao độ min ${s.elevMinM!.toStringAsFixed(1)} m' : null);
                  return ListTile(
                    leading: CircleAvatar(
                      backgroundColor: color.withValues(alpha: 0.16),
                      child: Text(
                        '$scoreVal',
                        style: TextStyle(
                          color: color,
                          fontWeight: FontWeight.bold,
                          fontSize: 13,
                        ),
                      ),
                    ),
                    title: Text(s.name),
                    subtitle: Text([
                      'Nguy cơ ${riskLabel(s.level).toLowerCase()} ($scoreVal/100)',
                      ?reasonPreview,
                      if (s.floodedReports > 0) '${s.floodedReports} báo cáo ngập',
                    ].join(' · ')),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => widget.onTap(s),
                  );
                },
              ),
      ),
    ]);
  }
}
