## Merge WebGrab fragments with the local EPG; WebGrab wins for duplicate channel IDs.
param([switch]$ReportOnly)

$EPGSource = "\\ragnar\f\wwwroot\EPGStrong.xml"

$mytemp = "\\ragnar\f\Temp\mytemp.xml"
$EPG = "\\ragnar\f\wwwroot\EPG.xml"
$tempDirectory = "\\ragnar\f\Temp"
$outputDirectory = Split-Path -Parent $EPG

if (-not $ReportOnly -and -not (Test-Path -LiteralPath $EPGSource)) {
	throw "EPG source not found: $EPGSource"
}
if (-not (Test-Path -LiteralPath $tempDirectory)) {
	throw "EPG temp directory not found: $tempDirectory"
}
if (-not $ReportOnly -and -not (Test-Path -LiteralPath $outputDirectory)) {
	throw "EPG output directory not found: $outputDirectory"
}


$listsCount = 55
$encoding = New-Object System.Text.UTF8Encoding($false)
$duplicateReport = Join-Path $PSScriptRoot "WebGrabDuplicates.csv"
$duplicateGroups = New-Object 'System.Collections.Generic.Dictionary[string,object]' ([System.StringComparer]::Ordinal)

function Get-DuplicateGroupKey {
	param([string[]]$Values)

	$builder = New-Object System.Text.StringBuilder
	foreach ($value in $Values) {
		$normalizedValue = if ($null -eq $value) { "" } else { $value }
		[void]$builder.Append($normalizedValue.Length).Append(":").Append($normalizedValue)
	}
	return $builder.ToString()
}

function Add-WebGrabOccurrence {
	param(
		[System.Collections.Generic.Dictionary[string,object]]$Groups,
		[string]$Key,
		[string]$DuplicateType,
		[string]$ChannelId,
		[string]$ChannelName,
		[string]$Start,
		[string]$Stop,
		[string]$Title,
		[string]$FragmentName
	)

	if (-not $Groups.ContainsKey($Key)) {
		$sourceCounts = New-Object 'System.Collections.Generic.Dictionary[string,int]' ([System.StringComparer]::Ordinal)
		$Groups.Add($Key, [PSCustomObject]@{
			DuplicateType = $DuplicateType
			ChannelId = $ChannelId
			ChannelName = $ChannelName
			Start = $Start
			Stop = $Stop
			Title = $Title
			Occurrences = 0
			SourceCounts = $sourceCounts
		})
	}

	$group = $Groups[$Key]
	$group.Occurrences++
	if ($group.SourceCounts.ContainsKey($FragmentName)) {
		$group.SourceCounts[$FragmentName]++
	} else {
		$group.SourceCounts.Add($FragmentName, 1)
	}
}

if ($ReportOnly) {
	Write-Host "Report-only mode: scanning existing WebGrab fragments without refreshing or rebuilding EPG.xml."
} else {
	Write-Host "Refreshing $listsCount EPG fragments from WebGrab..."
	for ($i = 1; $i -le $listsCount; $i++) {
		$source = "\\ragnar\f\WebGrabFiles\list$($i)\guide.xml"
		$dest = Join-Path $tempDirectory "temp$($i).xml"
		Write-Host "Refreshing fragment $i/$listsCount (temp$($i).xml)..."
		if (Test-Path -LiteralPath $source) {
			Get-Content $source | Select-Object -SkipLast 1 | Set-Content $mytemp -Encoding UTF8
			Get-Content $mytemp | Select-Object -Skip 2 | Set-Content $dest -Encoding UTF8
			Remove-Item $mytemp -ErrorAction SilentlyContinue
		} else {
			Write-Host "Skipping missing source: $source" -ForegroundColor Yellow
		}
	}
}

$fragmentFiles = @(Get-ChildItem -LiteralPath $tempDirectory -Filter "temp*.xml" -File -ErrorAction SilentlyContinue |
	Sort-Object Name)
$webGrabChannelIds = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
$fragmentContents = New-Object 'System.Collections.Generic.List[object]'
$fragmentIndex = 0

Write-Host "Scanning $($fragmentFiles.Count) temp fragments for WebGrab channel IDs..."
$channelPattern = '<channel\b(?<attributes>[^>]*)>(?<body>.*?)</channel\s*>'
$programmePattern = '<programme\b(?<attributes>[^>]*)>(?<body>.*?)</programme\s*>'
$attributeValuePattern = '\b{0}\s*=\s*["''](?<value>[^"'']*)["'']'
$singleline = [System.Text.RegularExpressions.RegexOptions]::Singleline
foreach ($fragmentFile in $fragmentFiles) {
	$fragmentIndex++
	Write-Host "Scanning fragment $fragmentIndex/$($fragmentFiles.Count): $($fragmentFile.Name)..."
	$fragmentText = [System.IO.File]::ReadAllText($fragmentFile.FullName)
	if ([string]::IsNullOrWhiteSpace($fragmentText)) {
		Write-Host "Skipping empty fragment: $($fragmentFile.Name)" -ForegroundColor Yellow
		continue
	}

	foreach ($match in [System.Text.RegularExpressions.Regex]::Matches(
		$fragmentText, '<channel\b[^>]*\bid="([^"]+)"'
	)) {
		[void]$webGrabChannelIds.Add($match.Groups[1].Value)
	}

	foreach ($match in [System.Text.RegularExpressions.Regex]::Matches($fragmentText, $channelPattern, $singleline)) {
		$attributes = $match.Groups["attributes"].Value
		$idMatch = [System.Text.RegularExpressions.Regex]::Match(
			$attributes, ($attributeValuePattern -f "id")
		)
		if (-not $idMatch.Success) { continue }

		$channelId = [System.Net.WebUtility]::HtmlDecode($idMatch.Groups["value"].Value)
		$channelName = ""
		$nameMatch = [System.Text.RegularExpressions.Regex]::Match(
			$match.Groups["body"].Value, '<display-name\b[^>]*>(?<value>.*?)</display-name\s*>', $singleline
		)
		if ($nameMatch.Success) {
			$channelName = [System.Net.WebUtility]::HtmlDecode(
				[System.Text.RegularExpressions.Regex]::Replace($nameMatch.Groups["value"].Value, '<[^>]+>', '')
			)
		}
		$key = Get-DuplicateGroupKey @("channel", $channelId)
		Add-WebGrabOccurrence -Groups $duplicateGroups -Key $key -DuplicateType "Channel" `
			-ChannelId $channelId -ChannelName $channelName -Start "" -Stop "" -Title "" `
			-FragmentName $fragmentFile.Name
	}

	foreach ($match in [System.Text.RegularExpressions.Regex]::Matches($fragmentText, $programmePattern, $singleline)) {
		$attributes = $match.Groups["attributes"].Value
		$channelMatch = [System.Text.RegularExpressions.Regex]::Match(
			$attributes, ($attributeValuePattern -f "channel")
		)
		$startMatch = [System.Text.RegularExpressions.Regex]::Match(
			$attributes, ($attributeValuePattern -f "start")
		)
		$stopMatch = [System.Text.RegularExpressions.Regex]::Match(
			$attributes, ($attributeValuePattern -f "stop")
		)
		if (-not $channelMatch.Success -or -not $startMatch.Success -or -not $stopMatch.Success) { continue }

		$channelId = [System.Net.WebUtility]::HtmlDecode($channelMatch.Groups["value"].Value)
		$start = [System.Net.WebUtility]::HtmlDecode($startMatch.Groups["value"].Value)
		$stop = [System.Net.WebUtility]::HtmlDecode($stopMatch.Groups["value"].Value)
		$title = ""
		$titleMatch = [System.Text.RegularExpressions.Regex]::Match(
			$match.Groups["body"].Value, '<title\b[^>]*>(?<value>.*?)</title\s*>', $singleline
		)
		if ($titleMatch.Success) {
			$title = [System.Net.WebUtility]::HtmlDecode(
				[System.Text.RegularExpressions.Regex]::Replace($titleMatch.Groups["value"].Value, '<[^>]+>', '')
			)
		}
		$key = Get-DuplicateGroupKey @("programme", $channelId, $start, $stop, $title)
		Add-WebGrabOccurrence -Groups $duplicateGroups -Key $key -DuplicateType "Programme" `
			-ChannelId $channelId -ChannelName "" -Start $start -Stop $stop -Title $title `
			-FragmentName $fragmentFile.Name
	}

	$fragmentContents.Add([PSCustomObject]@{ Name = $fragmentFile.Name; Text = $fragmentText })
}

$duplicateRows = @(
	foreach ($group in $duplicateGroups.Values) {
		if ($group.Occurrences -lt 2) { continue }
		$fragments = @(
			foreach ($name in $group.SourceCounts.Keys | Sort-Object) {
				"$name ($($group.SourceCounts[$name]))"
			}
		) -join "; "
		[PSCustomObject]@{
			DuplicateType = $group.DuplicateType
			ChannelId = $group.ChannelId
			ChannelName = $group.ChannelName
			Start = $group.Start
			Stop = $group.Stop
			Title = $group.Title
			Occurrences = $group.Occurrences
			Fragments = $fragments
		}
	}
)
$duplicateReportLines = if ($duplicateRows.Count) {
	@($duplicateRows | Sort-Object DuplicateType, ChannelId, Start, Title | ConvertTo-Csv -NoTypeInformation)
} else {
	@('"DuplicateType","ChannelId","ChannelName","Start","Stop","Title","Occurrences","Fragments"')
}
[System.IO.File]::WriteAllLines($duplicateReport, [string[]]$duplicateReportLines, $encoding)
$duplicateChannelCount = @($duplicateRows | Where-Object DuplicateType -eq "Channel").Count
$duplicateProgrammeCount = @($duplicateRows | Where-Object DuplicateType -eq "Programme").Count
Write-Host "Wrote $duplicateChannelCount duplicate channel ID group(s) and $duplicateProgrammeCount duplicate programme group(s) to $duplicateReport."

if ($ReportOnly) {
	Write-Host "Report-only mode complete; EPG.xml was not modified."
	return
}

Write-Host "Loading EPGStrong.xml and preferring WebGrab for $($webGrabChannelIds.Count) channel IDs..."
$localText = [System.IO.File]::ReadAllText($EPGSource)
$strongChannelIds = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
foreach ($match in [System.Text.RegularExpressions.Regex]::Matches(
	$localText, '<channel\b[^>]*\bid="([^"]+)"'
)) {
	[void]$strongChannelIds.Add($match.Groups[1].Value)
}
$overlappingIds = New-Object 'System.Collections.Generic.List[string]'
foreach ($channelId in $strongChannelIds) {
	if ($webGrabChannelIds.Contains($channelId)) { $overlappingIds.Add($channelId) }
}

$removedStrongChannels = 0
$removedStrongProgrammes = 0
if ($overlappingIds.Count) {
	$escapedIds = foreach ($channelId in $overlappingIds) {
		[System.Text.RegularExpressions.Regex]::Escape($channelId)
	}
	$idAlternation = [string]::Join("|", $escapedIds)
	$strongNodePattern = '(?s)(<channel\b(?=[^>]*\bid="(?:' + $idAlternation +
		')")[^>]*>.*?</channel>)|(<programme\b(?=[^>]*\bchannel="(?:' + $idAlternation +
		')")[^>]*>.*?</programme>)'
	foreach ($match in [System.Text.RegularExpressions.Regex]::Matches($localText, $strongNodePattern)) {
		if ($match.Groups[1].Success) { $removedStrongChannels++ }
		if ($match.Groups[2].Success) { $removedStrongProgrammes++ }
	}
	$localText = [System.Text.RegularExpressions.Regex]::Replace($localText, $strongNodePattern, "")
}
Write-Host "Removed $removedStrongChannels Strong channel entries and $removedStrongProgrammes Strong programmes covered by WebGrab."

$closingTag = "</tv>"
$closingTagIndex = $localText.LastIndexOf($closingTag, [System.StringComparison]::OrdinalIgnoreCase)
if ($closingTagIndex -lt 0 -or $localText.Substring($closingTagIndex + $closingTag.Length).Trim()) {
	throw "EPGStrong.xml does not end with a valid </tv> root element."
}
$rootPrefix = $localText.Substring(0, $closingTagIndex)
$tempOutput = Join-Path $outputDirectory ("EPG.xml." + [Guid]::NewGuid().ToString("N") + ".tmp")
$fragmentIndex = 0
$appendedFragments = 0

Write-Host "Appending $($fragmentContents.Count) WebGrab fragments; duplicate entries within WebGrab are retained..."
try {
	$writer = New-Object System.IO.StreamWriter($tempOutput, $false, $encoding)
	try {
		$writer.Write($rootPrefix)
		foreach ($fragment in $fragmentContents) {
			$fragmentIndex++
			Write-Host "Appending fragment $fragmentIndex/$($fragmentContents.Count): $($fragment.Name)..."
			$writer.Write($fragment.Text)
			$appendedFragments++
		}
		$writer.WriteLine()
		$writer.Write($closingTag)
	}
	finally {
		$writer.Dispose()
	}

	Move-Item -LiteralPath $tempOutput -Destination $EPG -Force
}
catch {
	Remove-Item -LiteralPath $tempOutput -Force -ErrorAction SilentlyContinue
	throw
}

Write-Host "Combined EPG written to $EPG; appended $appendedFragments fragment files."